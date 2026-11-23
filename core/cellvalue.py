"""单元格取值归一化：飞书原生值与企微 CellValue 的统一解析。

飞书多维表格读回的是「原生值」（字符串 / 数字 / bool / 关联对象数组），
企微智能表格 get_records 读回的是统一的 CellValue 包装：

    {"用户问题": [{"type": "text", "text": "..."}], "评估得分": 123}

两者混用会让上层出现两类静默错误，必须在这里一次性收敛：

1. 企微布尔类字段是单选文本 "0" / "1"，``bool("0")`` 为 True，
   会把停用记录误判为启用；
2. 企微多选字段的选项文本可能带前导空格（表内选项定义的历史缺陷），
   直接用 ``platform in platforms`` 匹配会漏掉除第一项外的全部选项。

本模块不依赖任何后端，供 pipeline / dashboard / wecom_client 共用。
"""
from __future__ import annotations

from typing import Any

# CellValue 的 type 字段在企微侧目前观测到的取值
_CELL_TEXT_TYPES = {"text", "url", "phone_number", "email", "barcode"}


def cell_text(value: Any) -> str:
    """把任意后端返回的单值转成去空白的字符串；空值返回空串。

    兼容：
    - "abc"                                  （飞书文本）
    - [{"type": "text", "text": "abc"}]      （企微 CellValue）
    - {"text": "abc"}                        （飞书富文本 / 老格式）
    - [{"text": "abc", "link": "..."}]       （飞书超链接）
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        return cell_text(value[0])
    if isinstance(value, dict):
        for key in ("text", "name", "title", "link"):
            inner = value.get(key)
            if isinstance(inner, str):
                return inner.strip()
        return ""
    return str(value).strip()


def cell_text_list(value: Any) -> list[str]:
    """把多值字段（多选 / 关联展示值）转成去空白的字符串列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out = [cell_text(v) for v in value]
        return [v for v in out if v]
    single = cell_text(value)
    return [single] if single else []


def cell_bool(value: Any) -> bool:
    """把布尔类字段转成 bool。

    飞书复选框返回 True/False；企微是单选文本 "1" / "0"。
    注意 ``bool("0")`` 为 True，因此不能直接用 bool() 包裹。
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, (list, tuple)):
        if not value:
            return False
        return cell_bool(value[0])
    if isinstance(value, dict):
        # 企微复选框可能是 {"value": true} 形态
        if "value" in value:
            return cell_bool(value["value"])
        return cell_bool(value.get("text"))
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y", "是", "on"):
        return True
    if text in ("0", "false", "no", "n", "否", "off", ""):
        return False
    # 非空字符串按真处理，与飞书复选框语义保持一致
    return bool(text)


def cell_bool_strict(value: Any) -> bool:
    """Prove an **explicitly present** ``is_mock`` value is exactly 0 or 1.

    This is deliberately stricter than :func:`cell_bool`: a checkbox may treat
    unknown text as truthy, but an environment identity marker must never be
    guessed. In particular ``None``, ``""``, ``[]`` and ``{}`` are *not* valid
    spellings of 0 - they are values whose environment cannot be proven, so
    they raise ``ValueError`` and the whole import is refused before any write.
    A multi-element list/tuple is rejected for the same reason: trusting only
    the first element would let ``[0, 1]`` masquerade as formal data.

    "Field missing" is a different case and is handled by the caller
    (``environment.import_is_mock``); this function only ever sees a value that
    was explicitly supplied. Accepting empty or ambiguous values here would
    silently relabel an unproven record as formal data.
    """
    if isinstance(value, (list, tuple)):
        if not value:
            raise ValueError('is_mock 是空数组，无法证明环境身份')
        if len(value) != 1:
            # CellValue wrappers carry exactly one cell. More than one value
            # cannot prove a single environment identity, whatever they are.
            raise ValueError('is_mock 是多元素数组，无法证明唯一环境身份')
        return cell_bool_strict(value[0])
    if isinstance(value, dict):
        if 'value' in value:
            return cell_bool_strict(value['value'])
        if 'text' in value:
            return cell_bool_strict(value['text'])
        raise ValueError('is_mock 是空对象，无法证明环境身份')
    if value is None:
        raise ValueError('is_mock 显式为 null，无法证明环境身份')
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 0:
            return False
        if value == 1:
            return True
        raise ValueError('is_mock 必须是 0 或 1')
    text = str(value).strip().lower()
    if not text:
        raise ValueError('is_mock 是空字符串，无法证明环境身份')
    if text in ('1', 'true', 'yes', 'y', '是', 'on'):
        return True
    if text in ('0', 'false', 'no', 'n', '否', 'off'):
        return False
    raise ValueError(f'is_mock 取值无法判定为 0 或 1：{value!r}')


def cell_number(value: Any) -> float | None:
    """把数值字段转成 float；不可解析或空值返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, (list, tuple)):
        if not value:
            return None
        return cell_number(value[0])
    if isinstance(value, dict):
        for key in ("value", "text", "number"):
            if key in value:
                return cell_number(value[key])
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def unwrap_fields(fields: dict[str, Any]) -> dict[str, str | list[str] | None]:
    """整行归一化为可直接消费的字典（不做类型判断，只解 CellValue 外壳）。

    供调试与一次性脚本使用；正式链路请按需调用 cell_text / cell_bool。
    """
    out: dict[str, str | list[str] | None] = {}
    for key, raw in (fields or {}).items():
        if isinstance(raw, (list, tuple)) and len(raw) > 1:
            out[key] = cell_text_list(raw)
        elif isinstance(raw, (list, tuple)):
            out[key] = cell_text(raw)
        else:
            out[key] = cell_text(raw)
    return out
