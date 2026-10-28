"""回写后端门面：把飞书与企微智能表格包成同一套接口，支持单写 / 双写。

设计要点：
- 对流水线暴露的仍是飞书那套方法签名（link_field / url_field /
  create_record / batch_create_records / update_record / list_records），
  pipeline.py 无需感知后端差异。
- 双写期间**飞书为准**：飞书写入失败照旧抛出中断任务；企微写入失败只记
  日志与计数，绝不打断飞书链路，方便两轮数据对照后再切换。
- 关联字段在企微侧写不进去，门面负责把「飞书关联 record_id」翻译成
  「企微单选业务编号」（用户问题→Q-00xx、企业→ENT-000x），
  信源明细则统一带上本地生成的监测编号文本。

读取源（2026-10 新增）：
- 企微官方 get_records 已可读（Webhook 仍只写），所以 list_records 不再恒定
  走飞书，改由 read_source 决定：feishu（默认）/ wecom。
- 默认仍是飞书：切换失败时改一个环境变量即可秒级回退，这是硬要求。
- 企微侧支持 filter_spec 服务端过滤，词库拉取会把「启用状态 / 品牌 / 场景 /
  平台」下推到服务端，不再拉全量后在 Python 里筛（见 prompt_filter_spec）。
"""
from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

from loguru import logger

# 飞书侧是双向关联、企微侧必须换写业务键的字段
TRANSLATED_LINK_FIELDS = ("用户问题", "企业")


# 企微字段映射是按 V2 表结构建的，V1 契约字段名不同（关联词库/来源评估/
# 评估时间/测试平台），硬写会落残缺记录，所以必须显式判定兼容性。
V2_RECORD_LINK_PROMPT = "用户问题"
V2_SOURCE_LINK_EVAL = "AI GEO监测"

# 读取源；飞书在前表示「默认飞书」，切企微只是改配置，不删飞书代码路径
VALID_READ_SOURCES = ("feishu", "wecom")


def wecom_compatible(schema: Any) -> tuple[bool, str]:
    """判断当前表结构契约能否写企微，返回 (可用, 不可用原因)。"""
    if schema is None:
        return False, "未加载表结构契约（跳过预检时无法判定）"
    rf = getattr(schema, "record", None)
    sf = getattr(schema, "source", None)
    if getattr(rf, "link_prompt", None) != V2_RECORD_LINK_PROMPT:
        return False, (
            f"评估记录表关联字段是「{getattr(rf, 'link_prompt', None)}」，"
            f"不是 V2 的「{V2_RECORD_LINK_PROMPT}」"
        )
    if getattr(sf, "link_eval", None) != V2_SOURCE_LINK_EVAL:
        return False, (
            f"信源明细关联字段是「{getattr(sf, 'link_eval', None)}」，"
            f"不是 V2 的「{V2_SOURCE_LINK_EVAL}」"
        )
    return True, ""


class BackendFacade:
    """飞书 / 企微的统一回写入口。"""

    def __init__(
        self,
        feishu: Any,
        wecom: Any = None,
        backends: set[str] | frozenset[str] = frozenset({"feishu"}),
        entity_by_brand: dict[str, str] | None = None,
        entity_by_feishu_record_id: dict[str, str] | None = None,
        reader: Any = None,
        read_source: str = "feishu",
        sheet_by_table: dict[str, str] | None = None,
    ):
        self.feishu = feishu
        self.wecom = wecom
        self.backends = set(backends)
        self.entity_by_brand = entity_by_brand or {}
        self.entity_by_feishu_record_id = entity_by_feishu_record_id or {}
        # 只读通道：reader 为 None 或 read_source=feishu 时恒定走飞书
        self.reader = reader
        self.read_source = (
            read_source if read_source in VALID_READ_SOURCES else "feishu"
        )
        self.sheet_by_table = dict(sheet_by_table or {})

        # 飞书词库 record_id → {code, brand, entity_ids}
        self._prompt_meta: dict[str, dict[str, Any]] = {}
        # 飞书评估记录 record_id → 企微监测编号
        self._code_by_feishu: dict[str, str] = {}
        self._lock = threading.Lock()

        self.sync_errors: list[dict[str, str]] = []
        self.stats = {
            "record_wecom_ok": 0, "record_wecom_fail": 0,
            "source_wecom_ok": 0, "source_wecom_fail": 0,
            "update_wecom_ok": 0, "update_wecom_fail": 0,
        }

    # ---------------------------------------------------------- 开关

    @property
    def use_feishu(self) -> bool:
        return "feishu" in self.backends

    @property
    def use_wecom(self) -> bool:
        return (
            "wecom" in self.backends
            and self.wecom is not None
            and self.wecom.is_configured()
        )

    @property
    def use_wecom_read(self) -> bool:
        """是否真的从企微读（配置齐全才算，缺失时静默回落飞书）。"""
        return (
            self.read_source == "wecom"
            and self.reader is not None
            and self.reader.is_configured()
        )

    @property
    def supports_server_filter(self) -> bool:
        """企微侧可把过滤条件下推到服务端；飞书侧只能拉全量后本地筛。"""
        return self.use_wecom_read

    def describe(self) -> str:
        active = []
        if self.use_feishu:
            active.append("飞书")
        if self.use_wecom:
            active.append("企微")
        write_desc = " + ".join(active) or "无（只读）"
        return f"写={write_desc} / 读={'企微' if self.use_wecom_read else '飞书'}"

    # ---------------------------------------------------------- 读源映射

    def _sheet_of(self, table: str) -> str:
        """飞书 table_id → 企微 sheet_id；映射缺失直接抛错，禁止静默走飞书。"""
        sheet = self.sheet_by_table.get(table)
        if not sheet:
            raise RuntimeError(
                f"表 {table} 未配置企微 sheet_id（config/wecom_fields.json 的 "
                f"sheet_by_role），无法用企微作为读取源；请把 READ_SOURCE 改回 feishu"
            )
        return sheet

    def prompt_filter_spec(
        self,
        fields: Any,
        brand: str | None = None,
        scene: str | None = None,
        platform: str | None = None,
    ) -> dict | None:
        """按当前表契约构造企微词库过滤条件；飞书源返回 None。

        把「启用状态=1 + 品牌 / 场景 / 平台」下推到服务端过滤，
        避免每轮都拉全量词库再在 Python 里逐条判断。
        """
        if not self.supports_server_filter or fields is None:
            return None
        builder = getattr(self.reader, "prompt_filter", None)
        if not callable(builder):
            return None
        return builder(
            enabled_field=getattr(fields, "enabled", "启用状态"),
            brand_field=getattr(fields, "brand", "品牌标识"),
            scene_field=getattr(fields, "scene", "适用场景"),
            platform_field=getattr(fields, "platforms", "目标测试平台"),
            brand=brand,
            scene=scene,
            platform=platform,
        )

    # ---------------------------------------------------------- 词库登记

    def register_prompt(
        self,
        feishu_record_id: str,
        code: str,
        brand: str,
        entity_ids: list[str] | None = None,
    ) -> None:
        """登记飞书词库行，供企微侧把关联 ID 翻译成业务编号。"""
        with self._lock:
            self._prompt_meta[feishu_record_id] = {
                "code": code or "",
                "brand": brand or "",
                "entity_ids": list(entity_ids or []),
            }

    # ---------------------------------------------------------- 字段构造

    def _shaper(self) -> Any:
        """按主写入端构造字段值。

        双写时以飞书为准（沿用原行为，值仍是飞书关联/URL 结构）；
        只写企微时改用企微客户端，关联字段退化为业务编号文本。
        """
        if self.use_feishu:
            return self.feishu
        if self.use_wecom:
            return self.wecom
        return self.feishu

    def link_field(self, ids: list[str]) -> Any:
        return self._shaper().link_field(ids)

    def url_field(self, url: str, text: str | None = None) -> Any:
        return self._shaper().url_field(url, text)

    def multi_url_field(self, urls: list[str]) -> Any:
        return self._shaper().multi_url_field(urls)

    # ---------------------------------------------------------- 读取

    def list_records(
        self, table: str, filter_spec: dict | None = None
    ) -> Iterator[dict[str, Any]]:
        """只读通道：按 read_source 选源；默认飞书，回退零成本。

        filter_spec 只在企微源生效（服务端过滤）；飞书源会忽略它，
        调用方仍需保留本地筛选作为兜底，两条路径行为必须一致。
        """
        if self.use_wecom_read:
            # 空的 filter_spec 会被后端判为非法，下发前先规整
            spec = filter_spec if (filter_spec or {}).get("conditions") else None
            yield from self.reader.list_records(self._sheet_of(table), filter_spec=spec)
        else:
            if filter_spec:
                logger.debug(
                    f"[backend] 飞书源不支持服务端过滤，忽略 filter_spec: {filter_spec}"
                )
            yield from self.feishu.list_records(table)

    # ---------------------------------------------------------- 写入

    def create_record(self, table: str, values: dict[str, Any]) -> str:
        """写一条评估记录。双写时返回飞书 record_id（企微编号内部留存）。"""
        feishu_id = ""
        if self.use_feishu:
            feishu_id = self.feishu.create_record(table, values)

        code = ""
        if "wecom" in self.backends:
            try:
                self._require_wecom()
                adapted = self._adapt_record(values)
                self._validate_fields({**adapted, "监测编号": adapted.get("监测编号") or "GEO-pending"}, "record")
                code = self.wecom.create_record(table, adapted)
                if not code:
                    raise RuntimeError("企微未返回写入编号")
                self.stats["record_wecom_ok"] += 1
            except Exception as exc:  # noqa: BLE001 - 后端异常必须转为可观察的同步失败      # 企微失败不影响飞书链路
                self.stats["record_wecom_fail"] += 1
                where = f"飞书已写入 {feishu_id}" if feishu_id else "飞书未写入"
                logger.error(f"[wecom] 评估记录写入失败（{where}）: {exc}")
                self._sync_failure("record", exc)

        if code:
            with self._lock:
                # 同时以飞书 ID 与自身编号为键，兼容「只写企微」模式
                self._code_by_feishu[feishu_id or code] = code
        return feishu_id or code

    def batch_create_records(self, table: str, rows: list[dict[str, Any]]) -> list[str]:
        """批量写信源明细。双写时返回飞书的记录 ID 列表。"""
        ids: list[str] = []
        if self.use_feishu:
            ids = self.feishu.batch_create_records(table, rows)

        if "wecom" in self.backends and rows:
            try:
                self._require_wecom()
                wrows = []
                for row in rows:
                    code = self._resolve_monitor_code(row.get("AI GEO监测"))
                    if not code:
                        raise RuntimeError("信源明细找不到对应监测编号")
                    adapted = {**row, "AI GEO监测": code}
                    self._validate_fields({**adapted, "明细编号": adapted.get("明细编号") or "SRC-pending"}, "source")
                    wrows.append(adapted)
                wecom_ids = self.wecom.batch_create_records(table, wrows)
                if len(wecom_ids) != len(wrows):
                    raise RuntimeError("企微信源写入返回数量不完整")
                self.stats["source_wecom_ok"] += len(wrows)
                if not self.use_feishu:
                    ids = wecom_ids
            except Exception as exc:  # noqa: BLE001 - 后端异常必须转为可观察的同步失败
                self.stats["source_wecom_fail"] += len(rows)
                self._sync_failure("source", exc)
        return ids

    def update_record(self, table: str, record_id: str, fields: dict[str, Any]) -> None:
        if self.use_feishu:
            self.feishu.update_record(table, record_id, fields)
        if "wecom" in self.backends:
            try:
                self._require_wecom()
                if not getattr(self.wecom, "supports_update", False):
                    raise RuntimeError("企微当前写入端不支持更新")
                self._validate_fields(fields, "record")
                target = self._code_by_feishu.get(record_id, record_id)
                resolver = getattr(self.wecom, "_resolve_record_id", None)
                if callable(resolver):
                    target = resolver(target)
                    if not target:
                        raise RuntimeError("企微找不到更新目标对应的记录")
                self.wecom.update_record(table, target, fields)
                self.stats["update_wecom_ok"] += 1
            except Exception as exc:  # noqa: BLE001 - 后端异常必须转为可观察的同步失败
                self.stats["update_wecom_fail"] += 1
                self._sync_failure("update", exc)

    def _require_wecom(self) -> None:
        if not self.use_wecom:
            raise RuntimeError("企微写入端未配置")
        if getattr(self.wecom, "dry_run", False):
            raise RuntimeError("企微为 dry-run 模式，未实际同步")

    def _validate_fields(self, values: dict[str, Any], role: str) -> None:
        field_map = getattr(self.wecom, f"{role}_fields", None)
        if field_map is None and hasattr(self.wecom, "_fields_of"):
            field_map = self.wecom._fields_of(self.wecom._sheet(role.upper()))
        if field_map is not None:
            missing = [name for name, value in values.items() if value is not None and value != "" and value != [] and not field_map.get(name)]
            if missing:
                raise RuntimeError(f"企微字段缺少映射：{'、'.join(missing)}")
            converter = getattr(self.wecom, "_to_cell", None)
            if callable(converter):
                dropped = [name for name, value in values.items() if value is not None and value != "" and value != [] and converter(name, value, field_map[name]) is None]
                if dropped:
                    raise RuntimeError(f"企微字段值无法转换：{'、'.join(dropped)}")

    def _sync_failure(self, operation: str, exc: Exception) -> None:
        with self._lock:
            self.sync_errors.append({"operation": operation, "error": str(exc)})
        if not self.use_feishu:
            raise RuntimeError(f"企微{operation}写入失败：{exc}") from exc
        logger.error(f"[wecom] {operation} 同步失败，保留飞书结果: {exc}")

    def sync_report(self) -> dict[str, Any]:
        """返回实际同步状态；跳过、字段丢失与更新不支持都属于失败。"""
        with self._lock:
            stats, errors = dict(self.stats), list(self.sync_errors)
        if "wecom" not in self.backends:
            status = "not_requested"
        elif errors:
            status = "partial" if self.use_feishu or any(value for key, value in stats.items() if key.endswith("_ok")) else "failed"
        elif any(stats.values()):
            status = "synced"
        else:
            status = "pending"
        return {"status": status, "stats": stats, "errors": errors}

    # ---------------------------------------------------------- 翻译

    def _adapt_record(self, values: dict[str, Any]) -> dict[str, Any]:
        """把飞书格式的评估记录翻译成企微可写格式。"""
        out = dict(values)
        prompt_code = self._resolve_prompt_code(values.get("用户问题"))
        if prompt_code:
            out["用户问题"] = prompt_code
        elif values.get("用户问题"):
            raise RuntimeError("用户问题关联缺少问题编号映射")

        entity_code = self._resolve_entity(values.get("企业"), values.get("用户问题"))
        if entity_code:
            out["企业"] = entity_code
        elif values.get("企业"):
            raise RuntimeError("企业关联缺少实体编号映射")
        return out

    @staticmethod
    def _link_ids(value: Any) -> list[str]:
        """从飞书关联字段取值里抽出 record_id 列表。"""
        if isinstance(value, dict):
            return [str(i) for i in (value.get("link_record_ids") or []) if i]
        if isinstance(value, str):
            return [v for v in value.split(",") if v]
        if isinstance(value, list):
            return [str(v) for v in value if v]
        return []

    def _prompt_meta_of(self, link_value: Any) -> dict[str, Any]:
        ids = self._link_ids(link_value)
        if not ids:
            return {}
        with self._lock:
            return self._prompt_meta.get(ids[0], {})

    def _resolve_prompt_code(self, link_value: Any) -> str:
        """飞书词库 record_id → 企微单选用的「问题编号」(Q-00xx)。"""
        return str(self._prompt_meta_of(link_value).get("code") or "")

    def _resolve_entity(self, entity_link: Any, prompt_link: Any = None) -> str:
        """飞书企业关联 ID → 企微单选用的「实体编号」(ENT-000x)。

        优先按词库的品牌标识映射；拿不到品牌时退化用 record_id 直查。
        """
        for rid in self._link_ids(entity_link):
            if rid in self.entity_by_feishu_record_id:
                return self.entity_by_feishu_record_id[rid]
        brand = str(self._prompt_meta_of(prompt_link).get("brand") or "")
        return self.entity_by_brand.get(brand, "")

    def _resolve_monitor_code(self, link_value: Any) -> str:
        """信源明细的「AI GEO监测」：飞书 record_id → 本地生成的监测编号。"""
        ids = self._link_ids(link_value)
        with self._lock:
            for rid in ids:
                if rid in self._code_by_feishu:
                    return self._code_by_feishu[rid]
        # 只写企微模式下，link_field 返回的就是编号本身
        return ids[0] if ids and ids[0].startswith("GEO-") else ""

    def summary_line(self) -> str:
        s = self.stats
        return (
            f"企微写入：评估记录 成功 {s['record_wecom_ok']} / 失败 {s['record_wecom_fail']}；"
            f"信源明细 成功 {s['source_wecom_ok']} 条 / 失败 {s['source_wecom_fail']} 条"
        )
