"""企业微信智能表格 Webhook 写入客户端。

通过智能表格的「接收外部数据」Webhook 把监测结果回填到企微。
Webhook 是「只写不读」通道，写入后拿不回 record_id，所以信源明细与监测
记录之间用「监测编号」业务键（GEO-0189 / SRC-2074）关联，事后由
scripts/wecom_link_sources.py 解析成真正的跳转链接。

Webhook 限制（与 CLI 不同）：
- 关联字段、公式、自动编号、查找引用、创建/修改人/时间、群、附件 都不可写
- 日期必须是毫秒时间戳字符串
- 单选值必须与表格已有选项完全一致（否则 errcode 2023010）
- 频率 ≤ 3000 条/分/工作表；单批 ≤ 500 条
- Webhook URL 含敏感 key，绝不写入代码仓库或打印到日志

对齐真实表结构（2026-10 迁移后）：
- AI GEO监测库：监测编号 text / 监测时间 date_time / AI回答内容 text /
  评估得分·信源数量·各率值 number / 品牌露出状态·实体认知质检·用户问题·
  企业·写入状态·无品牌问题·自然发现 single_select
- 信源明细：明细编号·信源标题·信源链接·引用内容·AI GEO监测 text /
  抓取AI平台·信源平台名称·信源质量 single_select
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import requests
from loguru import logger

DEFAULT_TIMEOUT = 15
BATCH_LIMIT = 500

# 单选类字段（Webhook 需包成 [{"text": ...}]）
SELECT_FIELDS = {
    "AI平台", "品牌露出状态", "实体认知质检", "写入状态",
    "用户问题", "企业", "抓取AI平台", "信源平台名称", "信源质量",
}
# 单选但语义是布尔的字段：取值 '1' / '0'
BOOL_SELECT_FIELDS = {"无品牌问题", "自然发现"}
# 数值类字段
NUMBER_FIELDS = {
    "评估得分", "信源数量", "自然发现率值", "正向露出率值",
    "首位推荐率值", "未提及率值", "实体异常率值",
}
# 日期类字段（毫秒时间戳字符串）
DATE_FIELDS = {"监测时间"}
# 企微侧是纯文本、但飞书侧传的是 URL 对象的字段（拍平成 URL 字符串）
URLISH_TEXT_FIELDS = {"信源链接", "命中品牌信源网址"}


class WecomWebhookError(RuntimeError):
    """企微 Webhook 写入失败。"""


# ---------------------------------------------------------------- 顺序号分配


class SeqAllocator:
    """线程安全的业务键顺序号分配器。

    Webhook 只写不读，运行时拿不到表内当前最大值，所以把已分配到的号
    持久化到状态文件；下次启动重新读取，跨轮次连续。可用
    scripts/wecom_setup.py 按表内真实最大值重新对齐。
    """

    def __init__(self, state_path: str | Path, start_monitor: int = 0, start_source: int = 0):
        self.path = Path(state_path)
        self._start = {"monitor": int(start_monitor), "source": int(start_source)}
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> dict[str, int]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                return {
                    "monitor": int(data.get("monitor", self._start["monitor"])),
                    "source": int(data.get("source", self._start["source"])),
                }
            except (json.JSONDecodeError, ValueError, OSError) as exc:
                logger.warning(f"[wecom] 顺序号状态文件损坏，改用起始值: {exc}")
        return dict(self._start)

    def _persist(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self._state, ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning(f"[wecom] 顺序号状态写入失败（不影响本轮写入）: {exc}")

    def next_monitor(self) -> str:
        """返回下一个监测编号，形如 GEO-0189。"""
        with self._lock:
            self._state["monitor"] += 1
            code = f"GEO-{self._state['monitor']:04d}"
            self._persist()
            return code

    def next_source(self) -> str:
        """返回下一个信源明细编号，形如 SRC-2074。"""
        with self._lock:
            self._state["source"] += 1
            code = f"SRC-{self._state['source']:04d}"
            self._persist()
            return code

    def peek(self) -> dict[str, int]:
        with self._lock:
            return dict(self._state)


def load_field_map(path: str | Path) -> dict[str, Any]:
    """加载企微字段映射配置（字段名 → 字段 ID 等）。"""
    p = Path(path)
    if not p.exists():
        logger.warning(f"[wecom] 字段映射文件不存在: {p}")
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        logger.error(f"[wecom] {p} 解析失败: {exc}")
        return {}


# ---------------------------------------------------------------- 客户端


class WecomWebhookClient:
    """企微智能表格 Webhook 客户端（只写）。

    字段映射来自 config/wecom_fields.json（只存字段 ID，不含 URL / key）。
    """

    #: Webhook 通道拿不到 record_id，也就不支持 update
    supports_update = False

    def __init__(
        self,
        record_webhook: str,
        source_webhook: str,
        record_fields: dict[str, str],
        source_fields: dict[str, str],
        seq: SeqAllocator,
        dry_run: bool = False,
    ):
        self.record_webhook = record_webhook
        self.source_webhook = source_webhook
        self.record_fields = record_fields
        self.source_fields = source_fields
        self.seq = seq
        self.dry_run = dry_run
        self.written = {"record": 0, "source": 0}

    # ---------------------------------------------------------- 公共接口

    def is_configured(self) -> bool:
        """两张表的 Webhook 与字段映射都齐了才算可用。"""
        return bool(
            self.record_webhook
            and self.source_webhook
            and self.record_fields
            and self.source_fields
        )

    def create_record(self, table: str, fields: dict[str, Any]) -> str:
        """写入一条评估记录，返回本地生成的「监测编号」（不是 record_id）。"""
        monitor_code = self.seq.next_monitor()
        enriched = {**fields, "监测编号": monitor_code}
        payload = self._build(enriched, self.record_fields)
        if not self.dry_run and self.record_webhook and payload.get("add_records"):
            self._post(self.record_webhook, payload)
            self.written["record"] += 1
        logger.debug(f"[wecom] 评估记录已写入: {monitor_code}")
        return monitor_code

    def batch_create_records(self, table: str, rows: list[dict[str, Any]]) -> list[str]:
        """批量写入信源明细，返回生成的明细编号列表。

        调用方需保证每行带「AI GEO监测」= 监测编号（业务键，纯文本）。
        """
        if not rows:
            return []
        missing = [i for i, r in enumerate(rows, 1) if not r.get("AI GEO监测")]
        if missing:
            logger.warning(f"[wecom] {len(missing)} 条信源明细缺少监测编号，将无关联写入")

        prepared: list[dict[str, Any]] = []
        ids: list[str] = []
        for row in rows:
            enriched = {**row}
            if not enriched.get("明细编号"):
                enriched["明细编号"] = self.seq.next_source()
            ids.append(str(enriched["明细编号"]))
            prepared.append(enriched)

        total = 0
        for i in range(0, len(prepared), BATCH_LIMIT):
            chunk = prepared[i:i + BATCH_LIMIT]
            records = [self._translate(r, self.source_fields) for r in chunk]
            records = [r for r in records if r]
            if not records:
                continue
            payload = {"add_records": [{"values": r} for r in records]}
            if not self.dry_run and self.source_webhook:
                self._post(self.source_webhook, payload)
                total += len(records)
        self.written["source"] += total
        logger.debug(f"[wecom] 信源明细已写入 {total} 条")
        return ids

    def update_record(self, table: str, record_id: str, fields: dict[str, Any]) -> None:
        """Webhook 不支持 update，只记 warning，不抛异常。"""
        logger.warning(
            f"[wecom] Webhook 不支持 update，已忽略: "
            f"table={table} record_id={record_id} fields={list(fields)}"
        )

    def link_field(self, ids: list[str]) -> str:
        """对齐飞书客户端同名方法。

        企微关联字段不可写，用逗号分隔的业务编号文本代替，
        由 scripts/wecom_link_sources.py 解析成真正的跳转链接。
        """
        return ",".join(str(i) for i in ids if i)

    def url_field(self, url: str, text: str | None = None) -> list[dict[str, str]]:
        """对齐飞书客户端同名方法。"""
        return [{"text": text or url, "link": url}]

    def multi_url_field(self, urls: list[str]) -> list[dict[str, str]] | None:
        """对齐飞书客户端同名方法（多链接，企微侧会拍平成换行文本）。"""
        if not urls:
            return None
        return [{"text": u, "link": u} for u in urls]

    # ---------------------------------------------------------- 内部工具

    def _build(self, values: dict[str, Any], field_map: dict[str, str]) -> dict[str, Any]:
        translated = self._translate(values, field_map)
        if not translated:
            return {}
        return {"add_records": [{"values": translated}]}

    def _translate(self, values: dict[str, Any], field_map: dict[str, str]) -> dict[str, Any]:
        """字段名 → 字段 ID + 值格式转换；映射里没有的字段直接跳过。"""
        out: dict[str, Any] = {}
        for name, raw in values.items():
            fid = field_map.get(name)
            if not fid:
                logger.debug(f"[wecom] 字段 {name!r} 不在 schema 映射中，已跳过")
                continue
            value = self._format_value(name, raw)
            if value is None:          # None 表示该字段不写（如空率值）
                continue
            out[fid] = value
        return out

    def _format_value(self, field_name: str, value: Any) -> Any:
        """按字段类型转成 Webhook 接受的值格式；返回 None 表示跳过该字段。"""
        if value is None or value == "" or value == []:
            return None

        if field_name in URLISH_TEXT_FIELDS:
            return self._flatten_urls(value)

        if field_name in BOOL_SELECT_FIELDS:
            return [{"text": "1" if value else "0"}]

        if field_name in SELECT_FIELDS:
            if isinstance(value, list):
                if value and isinstance(value[0], dict) and "text" in value[0]:
                    return value
                return [{"text": str(v)} for v in value if v]
            return [{"text": str(value)}]

        if field_name in NUMBER_FIELDS:
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0

        if field_name in DATE_FIELDS:
            if isinstance(value, (int, float)):
                return str(int(value))
            try:
                return str(int(float(value)))
            except (TypeError, ValueError):
                return str(int(time.time() * 1000))

        return str(value)

    @staticmethod
    def _flatten_urls(value: Any) -> Any:
        """把飞书 URL 对象（[{'text','link'}]）拍平成企微纯文本 URL（多值换行）。"""
        if isinstance(value, list):
            urls: list[str] = []
            for v in value:
                if isinstance(v, dict):
                    url = v.get("link") or v.get("text") or ""
                else:
                    url = str(v)
                if url:
                    urls.append(url)
            return "\n".join(urls) if urls else None
        return str(value)

    def _post(self, url: str, payload: dict[str, Any]) -> None:
        """POST 到 Webhook；失败抛 WecomWebhookError（不重试，由上层决定）。"""
        try:
            resp = requests.post(
                url,
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                timeout=DEFAULT_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise WecomWebhookError(f"网络异常: {exc}") from exc
        try:
            body = resp.json()
        except ValueError:
            raise WecomWebhookError(
                f"响应非 JSON: status={resp.status_code} text={resp.text[:200]}"
            ) from None
        errcode = body.get("errcode")
        if errcode not in (0, None):
            raise WecomWebhookError(f"errcode={errcode} errmsg={body.get('errmsg', '')}")


def build_wecom_client(
    record_webhook: str,
    source_webhook: str,
    fields_file: str | Path,
    seq_file: str | Path,
    dry_run: bool = False,
) -> WecomWebhookClient | None:
    """从配置文件构造企微客户端；配置不全返回 None（调用方降级为仅飞书）。"""
    cfg = load_field_map(fields_file)
    if not cfg:
        return None
    seq_cfg = cfg.get("seq_start") or {}
    seq = SeqAllocator(
        state_path=seq_file,
        start_monitor=seq_cfg.get("monitor", 0),
        start_source=seq_cfg.get("source", 0),
    )
    return WecomWebhookClient(
        record_webhook=record_webhook,
        source_webhook=source_webhook,
        record_fields=cfg.get("record_fields") or {},
        source_fields=cfg.get("source_fields") or {},
        seq=seq,
        dry_run=dry_run,
    )


def build_seq_allocator(fields_file: str | Path, seq_file: str | Path) -> SeqAllocator:
    """按 config 里的 seq_start 构造编号分配器（写入两种通道共用同一份状态）。"""
    cfg = load_field_map(fields_file)
    seq_cfg = cfg.get("seq_start") or {}
    return SeqAllocator(
        state_path=seq_file,
        start_monitor=seq_cfg.get("monitor", 0),
        start_source=seq_cfg.get("source", 0),
    )


# ================================================================ 读取通道
#
# Webhook 只能写、读不回来，所以「读」必须走官方智能表格接口：
#   POST https://qyapi.weixin.qq.com/cgi-bin/wedoc/smartsheet/get_records
#   （鉴权）GET  https://qyapi.weixin.qq.com/cgi-bin/gettoken?corpid=&corpsecret=
#
# 读取层与写入层刻意拆成两个类：WecomWebhookClient 是无状态只写通道，
# 读客户端要额外承担 token 生命周期、分页和 CellValue 解析，混在一起会让
# Webhook 侧的单测与职责边界被破坏。
#
# 与飞书的差异（已在 core/cellvalue.py 统一收敛）：
# - 记录容器是 records[]，字段值统一包成 CellValue：[{"type":"text","text":"..."}]
# - 布尔类字段是单选文本 "1"/"0"，bool("0") 为 True，必须显式转换
# - 多选字段是选项文本数组，历史数据带前导空格，必须 strip

TOKEN_URL = "https://qyapi.weixin.qq.com/cgi-bin/gettoken"
GET_RECORDS_URL = "https://qyapi.weixin.qq.com/cgi-bin/wedoc/smartsheet/get_records"
ADD_RECORDS_URL = "https://qyapi.weixin.qq.com/cgi-bin/wedoc/smartsheet/add_records"
UPDATE_RECORDS_URL = "https://qyapi.weixin.qq.com/cgi-bin/wedoc/smartsheet/update_records"
GET_FIELDS_URL = "https://qyapi.weixin.qq.com/cgi-bin/wedoc/smartsheet/get_fields"
# 与飞书侧一致：token 提前 5 分钟刷新，避免临界过期
_TOKEN_REFRESH_MARGIN_SECONDS = 300
# 触发强制重取 token 后重试一次的业务错误码（access_token 无效/过期）
_TOKEN_INVALID_CODES = {40014, 42001, 40001}

# get_records 返回体里标识「还有下一页」的字段名（不同版本见过 has_more / has_next）
_HAS_MORE_KEYS = ("has_more", "has_next", "has_more_records")


class WecomTokenError(RuntimeError):
    """企微 access_token 获取失败。"""


class WecomSheetError(RuntimeError):
    """企微智能表格读取失败（业务 errcode != 0）。"""


class WecomTokenManager:
    """corpid / corpsecret → access_token，进程内缓存 + 提前刷新。

    token 只存内存，绝不落盘；corpid/secret 只从 .env 读取。
    """

    def __init__(self, corpid: str, corpsecret: str, timeout: int = 15):
        self._corpid = corpid or ""
        self._corpsecret = corpsecret or ""
        self._timeout = timeout
        self._lock = threading.Lock()
        self._token = ""
        self._expire_at = 0.0

    def is_configured(self) -> bool:
        return bool(self._corpid and self._corpsecret)

    def get(self) -> str:
        """返回有效 token；剩余有效期不足 5 分钟时重新获取。"""
        with self._lock:
            if self._token and time.time() < self._expire_at:
                return self._token
            self._fetch()
            return self._token

    def invalidate(self) -> None:
        with self._lock:
            self._token = ""
            self._expire_at = 0.0

    def _fetch(self) -> None:
        try:
            resp = requests.get(
                TOKEN_URL,
                params={"corpid": self._corpid, "corpsecret": self._corpsecret},
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise WecomTokenError(f"网络异常: {exc}") from exc
        try:
            body = resp.json()
        except ValueError:
            raise WecomTokenError(
                f"响应非 JSON: status={resp.status_code} text={resp.text[:200]}"
            ) from None
        errcode = body.get("errcode")
        if errcode not in (0, None) or not body.get("access_token"):
            raise WecomTokenError(f"errcode={errcode} errmsg={body.get('errmsg', '')}")
        self._token = str(body["access_token"])
        self._expire_at = (
            time.time() + int(body.get("expires_in", 7200)) - _TOKEN_REFRESH_MARGIN_SECONDS
        )
        logger.debug("[wecom] 已刷新 access_token")


class WecomSheetReader:
    """企微智能表格只读客户端。

    对外产出与飞书同形的 ``{record_id, fields}``，fields 的值已解掉
    CellValue 外壳（用 core/cellvalue.py 的语义），让下游零感知后端差异。

    Usage:
        reader = WecomSheetReader(token_mgr, docid, {"PROMPT": "fW9yzU"})
        for item in reader.list_records("fW9yzU", filter_spec=fs):
            ...
    """

    def __init__(
        self,
        tokens: WecomTokenManager,
        docid: str,
        sheet_by_role: dict[str, str] | None = None,
        timeout: int = 20,
        dry_run: bool = False,
    ):
        self.tokens = tokens
        self.docid = docid
        self.sheet_by_role = dict(sheet_by_role or {})
        self.timeout = timeout
        self.dry_run = dry_run

    def is_configured(self) -> bool:
        return bool(self.docid) and self.tokens.is_configured() and bool(self.sheet_by_role)

    # ---------------------------------------------------------- 过滤构造

    @staticmethod
    def condition(field_title: str, field_type: str, operator: str, values: list[str]) -> dict:
        """构造一条 FilterSpec condition。

        单选 / 多选的值都传选项文本（后端自动匹配选项 ID），不需要 option id。
        """
        return {
            "field_title": field_title,
            "field_type": field_type,
            "operator": operator,
            "string_value": {"value": list(values)},
        }

    @staticmethod
    def filter_spec(conditions: list[dict], conjunction: str = "and") -> dict | None:
        """组装 filter_spec；无条件返回 None（空 filter_spec 会被后端判为非法）。"""
        if not conditions:
            return None
        return {"conjunction": conjunction, "conditions": conditions}

    @staticmethod
    def prompt_filter(
        enabled_field: str,
        brand_field: str,
        scene_field: str,
        platform_field: str,
        brand: str | None = None,
        scene: str | None = None,
        platform: str | None = None,
    ) -> dict | None:
        """词库常用过滤：启用状态 = 1 + 可选品牌 / 场景 / 平台。

        把「拉全量再在 Python 里筛」下推到服务端，30 行时体感不明显，
        但词库与信源明细（近 2000 行）量级上来后能省掉大量无效传输。
        """
        conds = [WecomSheetReader.condition(enabled_field, "single_select", "is", ["1"])]
        if brand:
            conds.append(WecomSheetReader.condition(brand_field, "single_select", "is", [brand]))
        if scene:
            conds.append(WecomSheetReader.condition(scene_field, "single_select", "is", [scene]))
        if platform:
            # 多选只能用 contains，且是选项文本精确匹配（不是子串）
            conds.append(WecomSheetReader.condition(platform_field, "select", "contains", [platform]))
        return WecomSheetReader.filter_spec(conds)

    # ---------------------------------------------------------- 读取

    def list_fields(self, sheet_id: str) -> list[dict[str, Any]]:
        """拉子表字段定义（预检用：校验契约字段是否齐全）。"""
        body = self._post({"docid": self.docid, "sheet_id": sheet_id}, url=GET_FIELDS_URL)
        return list(body.get("fields") or [])

    def list_records(
        self,
        sheet_id: str,
        field_titles: list[str] | None = None,
        filter_spec: dict | None = None,
        sort: list[dict] | None = None,
        limit: int = 1000,
    ) -> Iterator[dict[str, Any]]:
        """分页拉取子表记录，逐条产出 {record_id, fields}。

        filter_spec 由服务端执行过滤，调用方通常无需再本地筛一遍；
        传入空的 filter_spec 会被后端判为非法，故内部会先规整成 None。
        """
        offset = 0
        seen = 0
        while True:
            payload: dict[str, Any] = {
                "docid": self.docid,
                "sheet_id": sheet_id,
                "limit": min(limit, 1000),
                "offset": offset,
            }
            if field_titles:
                payload["field_titles"] = list(field_titles)
            if filter_spec and filter_spec.get("conditions"):
                payload["filter_spec"] = filter_spec
            if sort:
                payload["sort"] = sort

            body = self._post(payload)
            records = self._records_of(body)
            if not records:
                break
            for raw in records:
                yield self._normalize(raw)
            seen += len(records)
            offset += len(records)
            if not self._has_more(body) or len(records) < payload["limit"]:
                break
            if seen > 100000:      # 防御：后端分页异常时不允许无限翻页
                logger.warning(f"[wecom] 子表 {sheet_id} 分页超过 10 万条，已停止翻页")
                break

    # ---------------------------------------------------------- 归一化

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        """企微记录 → 飞书同形的 {record_id, fields}。

        fields 的值保留原始结构，由 core/cellvalue.py 在消费点按需解包，
        这样解析规则只有一处，不会再出现「某处忘了 strip」的隐式契约。
        """
        values = raw.get("values")
        if values is None:
            values = raw.get("fields") or {}
        return {
            "record_id": raw.get("record_id") or raw.get("RECORD_ID") or "",
            "fields": values,
        }

    @staticmethod
    def _records_of(body: dict[str, Any]) -> list[dict[str, Any]]:
        """兼容不同版本的记录容器键名。"""
        data = body.get("data") or body
        for key in ("records", "items", "rows"):
            value = data.get(key) if isinstance(data, dict) else None
            if isinstance(value, list):
                return value
        return []

    @staticmethod
    def _has_more(body: dict[str, Any]) -> bool:
        data = body.get("data") or body
        if not isinstance(data, dict):
            return False
        for key in _HAS_MORE_KEYS:
            if key in data:
                return bool(data[key])
        return False

    # ---------------------------------------------------------- 请求底层

    def _post(
        self,
        payload: dict[str, Any],
        url: str = GET_RECORDS_URL,
        _retried_token: bool = False,
    ) -> dict[str, Any]:
        try:
            resp = requests.post(
                url,
                params={"access_token": self.tokens.get()},
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise WecomSheetError(f"网络异常: {exc}") from exc
        try:
            body = resp.json()
        except ValueError:
            raise WecomSheetError(
                f"响应非 JSON: status={resp.status_code} text={resp.text[:200]}"
            ) from None

        errcode = body.get("errcode")
        if errcode in _TOKEN_INVALID_CODES and not _retried_token:
            logger.warning(f"[wecom] token 已失效(errcode={errcode})，重取后重试")
            self.tokens.invalidate()
            return self._post(payload, url, _retried_token=True)
        if errcode not in (0, None):
            raise WecomSheetError(
                f"errcode={errcode} errmsg={body.get('errmsg', '')} sheet={payload.get('sheet_id')}"
            )
        logger.debug(
            f"[wecom] get_records sheet={payload.get('sheet_id')} "
            f"offset={payload.get('offset')} 返回 {len(self._records_of(body))} 条"
        )
        return body


def build_wecom_reader(
    corpid: str,
    corpsecret: str,
    fields_file: str | Path,
    dry_run: bool = False,
) -> WecomSheetReader | None:
    """从配置文件构造企微只读客户端；配置不全返回 None（调用方保持走飞书）。"""
    cfg = load_field_map(fields_file)
    docid = cfg.get("docid") or ""
    sheet_by_role = cfg.get("sheet_by_role") or {}
    if not docid or not sheet_by_role:
        logger.warning("[wecom] 未配置 docid / sheet_by_role，读取源保持飞书")
        return None
    tokens = WecomTokenManager(corpid, corpsecret)
    if not tokens.is_configured():
        logger.warning("[wecom] 未配置 WECOM_CORPID / WECOM_CORPSECRET，读取源保持飞书")
        return None
    return WecomSheetReader(
        tokens=tokens, docid=docid, sheet_by_role=sheet_by_role, dry_run=dry_run
    )


# ===================================================================== 写入


class WecomSheetWriter:
    """企微智能表格官方 API 写入客户端（add_records / update_records）。

    与 Webhook 版的差别：
    - 用 field_title 寻址（Webhook 用 field_id），字段映射少维护一份；
    - 写入后能拿到真实 record_id，因此 update 可用，不再依赖事后补链脚本；
    - 值必须按官方 CellValue 规范包装，纯字符串/裸数字会被**静默丢弃**
      （errcode 仍为 0，这是本项目踩过的最贵的坑）：
        文本 → [{"type": "text", "text": ...}]
        日期 → 毫秒时间戳字符串
        单选 → [{"id": <option_id>, "text": <选项文本>}]
        数字 → float

    对外方法与 WecomWebhookClient 同名同义，可直接替换：
    create_record 返回「监测编号」业务键（不是 record_id），record_id 内部
    留档供 update_record 使用，这样 pipeline 里「评估记录 → 信源明细」的
    关联语义不需要改。
    """

    #: 业务键 → 子表角色
    _ROLE_OF_KIND = {"record": "RECORD", "source": "SOURCE"}

    #: 官方 API 能拿回 record_id，因此支持 update（Webhook 不支持）
    supports_update = True

    def __init__(
        self,
        tokens: WecomTokenManager,
        docid: str,
        sheet_by_role: dict[str, str] | None = None,
        seq: "SeqAllocator | None" = None,
        timeout: int = 20,
        dry_run: bool = False,
        strict_options: bool = False,
    ):
        self.tokens = tokens
        self.docid = docid
        # RECORD / SOURCE 两张表就够了；其余角色留作扩展
        self.sheet_by_role = dict(sheet_by_role or {})
        self.seq = seq
        self.timeout = timeout
        self.dry_run = dry_run
        # 单选选项缺失时：False=降级写文本并告警，True=直接抛错
        self.strict_options = strict_options

        self._fields: dict[str, dict[str, dict[str, Any]]] = {}
        self._record_by_code: dict[str, str] = {}
        self._code_by_record: dict[str, str] = {}
        self.written = {"record": 0, "source": 0, "update": 0}
        self._lock = threading.Lock()

    # ---------------------------------------------------------- 公共接口

    def is_configured(self) -> bool:
        return bool(self.docid) and self.tokens.is_configured() and bool(self.sheet_by_role)

    def create_record(self, table: str, fields: dict[str, Any]) -> str:
        """写一条评估记录，返回「监测编号」。

        table 参数只为对齐飞书签名，企微侧固定写 RECORD 子表。
        """
        sheet_id = self._sheet("RECORD")
        code = str(fields.get("监测编号") or "")
        if not code:
            code = self.seq.next_monitor() if self.seq else ""
        payload = {**fields, "监测编号": code}
        values = self._translate(payload, sheet_id)
        if not values:
            logger.warning("[wecom] 评估记录翻译后为空，跳过写入")
            return code

        if self.dry_run:
            logger.debug(f"[wecom][dry-run] add_records {list(values)}")
            return code

        body = self._post(ADD_RECORDS_URL, {
            "docid": self.docid, "sheet_id": sheet_id,
            "records": [{"values": values}],
        })
        record_id = self._first_record_id(body)
        with self._lock:
            if code and record_id:
                self._record_by_code[code] = record_id
                self._code_by_record[record_id] = code
            self.written["record"] += 1
        logger.debug(f"[wecom] 评估记录已写入 {code} (record_id={record_id})")
        return code

    def batch_create_records(self, table: str, rows: list[dict[str, Any]]) -> list[str]:
        """批量写信源明细，返回「明细编号」列表。"""
        if not rows:
            return []
        sheet_id = self._sheet("SOURCE")
        prepared: list[tuple[str, dict[str, Any]]] = []
        for row in rows:
            enriched = dict(row)
            code = str(enriched.get("明细编号") or "")
            if not code:
                code = self.seq.next_source() if self.seq else ""
                enriched["明细编号"] = code
            prepared.append((code, enriched))

        ids = [code for code, _ in prepared]
        if self.dry_run:
            logger.debug(f"[wecom][dry-run] add_records 信源 {len(prepared)} 条")
            return ids

        total = 0
        for i in range(0, len(prepared), BATCH_LIMIT):
            chunk = prepared[i:i + BATCH_LIMIT]
            records = []
            for _, row in chunk:
                values = self._translate(row, sheet_id)
                if values:
                    records.append({"values": values})
            if not records:
                continue
            self._post(ADD_RECORDS_URL, {
                "docid": self.docid, "sheet_id": sheet_id, "records": records,
            })
            total += len(records)
            time.sleep(0.2)
        self.written["source"] += total
        logger.debug(f"[wecom] 信源明细已写入 {total} 条")
        return ids

    def update_record(self, table: str, handle: str, fields: dict[str, Any]) -> None:
        """更新评估记录。

        handle 可以是 record_id，也可以是 create_record 返回的「监测编号」。
        """
        if not fields:
            return
        sheet_id = self._sheet("RECORD")
        record_id = self._resolve_record_id(handle)
        if not record_id:
            logger.warning(f"[wecom] 找不到 {handle!r} 对应的 record_id，更新已跳过")
            return
        values = self._translate(fields, sheet_id)
        if not values:
            return
        if self.dry_run:
            logger.debug(f"[wecom][dry-run] update_records {record_id} {list(values)}")
            return
        self._post(UPDATE_RECORDS_URL, {
            "docid": self.docid, "sheet_id": sheet_id,
            "records": [{"record_id": record_id, "values": values}],
        })
        self.written["update"] += 1

    def find_record_id(self, monitor_code: str) -> str:
        """Find an exact monitor code across pages for safe Workbench upsert."""
        return self._find_exact("RECORD", "监测编号", monitor_code, return_record_id=True)

    def find_source_codes(self, codes: list[str]) -> set[str]:
        """Return already written source business keys; exact scan avoids TEXT filter quirks."""
        wanted = {str(code) for code in codes if code}
        if not wanted:
            return set()
        return self._find_exact("SOURCE", "明细编号", wanted)

    def _find_exact(self, role: str, field_title: str, wanted, return_record_id: bool = False):
        targets = {str(wanted)} if isinstance(wanted, str) else set(wanted)
        sheet_id = self._sheet(role)
        offset, seen = 0, 0
        while True:
            body = self._post(GET_RECORDS_URL, {
                "docid": self.docid, "sheet_id": sheet_id,
                "field_titles": [field_title], "limit": 1000, "offset": offset,
            })
            records = WecomSheetReader._records_of(body)
            if not records:
                break
            for rec in records:
                values = rec.get("values") or rec.get("fields") or {}
                value = self._as_text(values.get(field_title)).strip()
                if value in targets:
                    if return_record_id:
                        record_id = str(rec.get("record_id") or "")
                        if record_id:
                            with self._lock:
                                self._record_by_code[value] = record_id
                                self._code_by_record[record_id] = value
                        return record_id
                    targets.discard(value)
            seen += len(records)
            offset += len(records)
            if len(records) < 1000:
                break
            if seen >= 100000:
                raise WecomSheetError(f"企微{role}表超过 100000 行，无法完成幂等查重；已停止补同步")
        return set(wanted) - targets if not return_record_id else ""

    def link_field(self, ids: list[str]) -> str:
        """关联字段在企微侧不存在，用业务编号（监测编号）当外键。"""
        return ",".join(str(i) for i in ids if i)

    def url_field(self, url: str, text: str | None = None) -> list[dict[str, str]]:
        return [{"text": text or url, "link": url}]

    def multi_url_field(self, urls: list[str]) -> list[dict[str, str]] | None:
        if not urls:
            return None
        return [{"text": u, "link": u} for u in urls]

    def summary(self) -> str:
        w = self.written
        return (
            f"官方API写入：评估记录 {w['record']} 条 / 信源明细 {w['source']} 条 / "
            f"更新 {w['update']} 次"
        )

    # ---------------------------------------------------------- 字段与类型

    def _sheet(self, role: str) -> str:
        sheet_id = self.sheet_by_role.get(role)
        if not sheet_id:
            raise WecomSheetError(
                f"未配置 {role} 子表 sheet_id（config/wecom_fields.json 的 sheet_by_role）"
            )
        return sheet_id

    def _fields_of(self, sheet_id: str) -> dict[str, dict[str, Any]]:
        """{字段标题: 字段定义}，按需拉取并缓存。"""
        if sheet_id in self._fields:
            return self._fields[sheet_id]
        body = self._post(GET_FIELDS_URL, {"docid": self.docid, "sheet_id": sheet_id})
        mapping: dict[str, dict[str, Any]] = {}
        for f in body.get("fields") or []:
            title = f.get("field_title")
            if title:
                mapping[title] = f
        if not mapping:
            raise WecomSheetError(f"子表 {sheet_id} 读不到字段定义")
        self._fields[sheet_id] = mapping
        return mapping

    @staticmethod
    def _options_of(fdef: dict[str, Any]) -> dict[str, str]:
        ftype = str(fdef.get("field_type") or "").lower().replace("field_type_", "")
        prop = fdef.get(f"property_{ftype}") or {}
        return {
            str(o.get("text") or "").strip(): str(o.get("id") or "")
            for o in (prop.get("options") or [])
        }

    def _translate(self, values: dict[str, Any], sheet_id: str) -> dict[str, Any]:
        """{字段标题: 业务值} → {字段标题: CellValue}，未定义的字段跳过。"""
        schema = self._fields_of(sheet_id)
        out: dict[str, Any] = {}
        for title, raw in values.items():
            fdef = schema.get(title)
            if not fdef:
                logger.debug(f"[wecom] 字段 {title!r} 不在子表 {sheet_id} 中，已跳过")
                continue
            cell = self._to_cell(title, raw, fdef)
            if cell is not None:
                out[title] = cell
        return out

    def _to_cell(self, title: str, raw: Any, fdef: dict[str, Any]) -> Any:
        if raw is None or raw == "" or raw == []:
            return None
        ftype = str(fdef.get("field_type") or "").upper()

        if ftype == "FIELD_TYPE_TEXT":
            text = self._as_text(raw)
            return [{"type": "text", "text": text}] if text != "" else None

        if ftype in ("FIELD_TYPE_NUMBER", "FIELD_TYPE_PROGRESS"):
            try:
                return float(raw)
            except (TypeError, ValueError):
                logger.warning(f"[wecom] {title} 不是合法数字: {raw!r}")
                return None

        if ftype == "FIELD_TYPE_DATE_TIME":
            return self._as_ms(raw)

        if ftype == "FIELD_TYPE_CHECKBOX":
            if isinstance(raw, str):
                return raw.strip().lower() in ("1", "true", "是", "yes")
            return bool(raw)

        if ftype in ("FIELD_TYPE_SINGLE_SELECT", "FIELD_TYPE_SELECT"):
            # 布尔语义的单选必须落成 '1'/'0'：直接传 True 会被后端当成新选项
            # 「True」自动创建，把布尔字段悄悄变成三态（实测踩过）。
            if isinstance(raw, bool):
                raw = "1" if raw else "0"
            return self._as_options(title, raw, fdef, multi=ftype == "FIELD_TYPE_SELECT")

        if ftype == "FIELD_TYPE_URL":
            text = self._as_text(raw)
            return [{"link": text, "text": text}] if text else None

        # 未支持的类型（成员/附件/地理位置等）不写，避免整批失败
        logger.debug(f"[wecom] 字段 {title} 类型 {ftype} 暂不支持写入，已跳过")
        return None

    def _as_options(
        self, title: str, raw: Any, fdef: dict[str, Any], multi: bool
    ) -> list[dict[str, str]] | None:
        options = self._options_of(fdef)
        items = raw if isinstance(raw, list) else [raw]
        out: list[dict[str, str]] = []
        for item in items:
            text = self._as_text(item).strip()
            if not text:
                continue
            oid = options.get(text)
            if oid:
                out.append({"id": oid, "text": text})
                continue
            if multi and options:
                # 多选少一个选项不该让整条记录失败，记警告后丢弃该项
                logger.warning(f"[wecom] {title} 选项不存在，已忽略: {text!r}")
                continue
            if self.strict_options:
                raise WecomSheetError(f"{title} 选项不存在: {text!r}（现有 {sorted(options)}）")
            logger.warning(f"[wecom] {title} 选项不存在，按纯文本写入: {text!r}")
            out.append({"text": text})
        if not out:
            return None
        return out if multi else out[:1]

    @staticmethod
    def _as_text(raw: Any) -> str:
        """把各种值形态拍平成文本（URL 对象取 link，多值换行拼接）。"""
        if isinstance(raw, str):
            return raw
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return str(raw)
        if isinstance(raw, dict):
            return str(raw.get("link") or raw.get("text") or raw.get("name") or "")
        if isinstance(raw, list):
            parts = [WecomSheetWriter._as_text(v) for v in raw]
            return "\n".join(p for p in parts if p)
        return str(raw)

    @staticmethod
    def _as_ms(raw: Any) -> str | None:
        """日期值 → 毫秒时间戳字符串（官方唯一接受的形态）。"""
        if isinstance(raw, bool):
            return None
        if isinstance(raw, (int, float)):
            return str(int(raw))
        if isinstance(raw, str):
            text = raw.strip()
            if text.isdigit():
                return text
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    moment = time.mktime(time.strptime(text, fmt))
                    return str(int(moment * 1000))
                except ValueError:
                    continue
        logger.warning(f"[wecom] 无法解析的日期值: {raw!r}")
        return None

    # ---------------------------------------------------------- 记录定位

    def _resolve_record_id(self, handle: str) -> str:
        if not handle:
            return ""
        with self._lock:
            if handle in self._record_by_code:
                return self._record_by_code[handle]
            if handle in self._code_by_record:
                return handle
        # 进程重启后映射丢失，按监测编号回查一次。
        # 注意：filter_spec 对 TEXT 字段的 is 会被后端忽略（返回首行而非空），
        # 所以必须回读校验监测编号，不能拿到 record_id 就信。
        if handle.startswith("GEO-"):
            sheet_id = self._sheet("RECORD")
            body = self._post(GET_RECORDS_URL, {
                "docid": self.docid, "sheet_id": sheet_id,
                "filter_spec": WecomSheetReader.filter_spec([
                    WecomSheetReader.condition("监测编号", "text", "is", [handle]),
                ]),
                "field_titles": ["监测编号"],
                "limit": 20,
            })
            for rec in body.get("records") or []:
                values = rec.get("values") or {}
                got = values.get("监测编号")
                text = got[0].get("text") if isinstance(got, list) and got else got
                if str(text or "").strip() != handle:
                    continue
                record_id = str(rec.get("record_id") or "")
                if record_id:
                    with self._lock:
                        self._record_by_code[handle] = record_id
                        self._code_by_record[record_id] = handle
                return record_id
            logger.warning(f"[wecom] 回查 {handle} 命中记录但监测编号不匹配，放弃更新")
            return ""
        return handle

    @staticmethod
    def _first_record_id(body: dict[str, Any]) -> str:
        for rec in body.get("records") or []:
            rid = rec.get("record_id")
            if rid:
                return str(rid)
        return ""

    # ---------------------------------------------------------- 请求底层

    def _post(self, url: str, payload: dict[str, Any], _retried_token: bool = False) -> dict[str, Any]:
        try:
            resp = requests.post(
                url,
                params={"access_token": self.tokens.get()},
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise WecomSheetError(f"网络异常: {exc}") from exc
        try:
            body = resp.json()
        except ValueError:
            raise WecomSheetError(
                f"响应非 JSON: status={resp.status_code} text={resp.text[:200]}"
            ) from None

        errcode = body.get("errcode")
        if errcode in _TOKEN_INVALID_CODES and not _retried_token:
            logger.warning(f"[wecom] token 已失效(errcode={errcode})，重取后重试")
            self.tokens.invalidate()
            return self._post(url, payload, _retried_token=True)
        if errcode not in (0, None):
            raise WecomSheetError(
                f"{url.rsplit('/', 1)[-1]} 失败 errcode={errcode} "
                f"errmsg={body.get('errmsg', '')}"
            )
        return body


def build_wecom_writer(
    corpid: str,
    corpsecret: str,
    fields_file: str | Path,
    seq: "SeqAllocator | None" = None,
    dry_run: bool = False,
) -> WecomSheetWriter | None:
    """从配置文件构造企微写入客户端；配置不全返回 None。"""
    cfg = load_field_map(fields_file)
    docid = cfg.get("docid") or ""
    sheet_by_role = cfg.get("sheet_by_role") or {}
    if not docid or not sheet_by_role:
        logger.warning("[wecom] 未配置 docid / sheet_by_role，写入改用 Webhook")
        return None
    tokens = WecomTokenManager(corpid, corpsecret)
    if not tokens.is_configured():
        logger.warning("[wecom] 未配置 WECOM_CORPID / WECOM_CORPSECRET，写入改用 Webhook")
        return None
    return WecomSheetWriter(
        tokens=tokens, docid=docid, sheet_by_role=sheet_by_role, seq=seq, dry_run=dry_run
    )
