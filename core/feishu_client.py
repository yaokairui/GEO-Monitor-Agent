"""飞书开放平台 API 封装：Tenant Token 缓存刷新、重试、多维表格读写。

写入格式对照飞书官方《多维表格记录数据结构》：
- 双向关联字段: {"link_record_ids": ["recXXX", ...]}
- 超链接字段:   {"text": 展示文本, "link": url}
- 日期时间字段: 毫秒级 Unix 时间戳 (int)
"""

from __future__ import annotations

import threading
import time
from typing import Any, Iterator, Optional

import requests
from loguru import logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal/"
API_BASE = "https://open.feishu.cn/open-apis"

# Token 提前 5 分钟刷新，避免临界过期
_TOKEN_REFRESH_MARGIN_SECONDS = 300

# 触发强制刷新 Token 后重试一次的业务错误码（Token 无效/过期）
_TOKEN_INVALID_CODES = {99991663, 99991661, 99991668}


class FeishuAPIError(RuntimeError):
    """飞书业务错误（code != 0）。"""

    def __init__(self, code: int, msg: str, path: str):
        self.code = code
        self.msg = msg
        super().__init__(f"飞书 API 错误 code={code} msg={msg} ({path})")


class _RetryableError(RuntimeError):
    """可重试的瞬时错误（网络异常 / 429 / 5xx）。"""


class FeishuBitableClient:
    """飞书多维表格客户端（线程安全）。

    Usage:
        client = FeishuBitableClient(app_id, app_secret, app_token)
        records = list(client.list_records("tblXXX"))
        record_id = client.create_record("tblXXX", {"字段": "值"})
    """

    def __init__(self, app_id: str, app_secret: str, app_token: str, max_retry: int = 3):
        self._app_id = app_id
        self._app_secret = app_secret
        self._app_token = app_token
        self._max_retry = max_retry
        self._session = requests.Session()
        self._lock = threading.Lock()
        self._tenant_token: Optional[str] = None
        self._token_expire_at: float = 0.0

    # ------------------------------------------------------------ Token 管理

    def _get_token(self) -> str:
        """获取缓存的 tenant_access_token，剩余有效期不足 5 分钟时刷新。"""
        with self._lock:
            if self._tenant_token and time.time() < self._token_expire_at:
                return self._tenant_token
            resp = self._session.post(
                TOKEN_URL,
                json={"app_id": self._app_id, "app_secret": self._app_secret},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") != 0:
                raise FeishuAPIError(data.get("code", -1), data.get("msg", ""), "tenant_access_token")
            self._tenant_token = data["tenant_access_token"]
            self._token_expire_at = time.time() + int(data.get("expire", 7200)) - _TOKEN_REFRESH_MARGIN_SECONDS
            logger.debug("已刷新 tenant_access_token")
            return self._tenant_token

    def _invalidate_token(self) -> None:
        with self._lock:
            self._tenant_token = None
            self._token_expire_at = 0.0

    # ------------------------------------------------------------ 请求底层

    @retry(
        retry=retry_if_exception_type((_RetryableError, requests.RequestException)),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _request(self, method: str, path: str, payload: Optional[dict] = None,
                 params: Optional[dict] = None, _retried_token: bool = False) -> dict:
        """带鉴权与重试的 API 请求，返回响应 data 部分。"""
        url = f"{API_BASE}{path}"
        try:
            resp = self._session.request(
                method,
                url,
                json=payload,
                params=params,
                headers={"Authorization": f"Bearer {self._get_token()}"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise _RetryableError(f"网络异常: {exc}") from exc

        if resp.status_code == 429 or resp.status_code >= 500:
            raise _RetryableError(f"HTTP {resp.status_code}: {resp.text[:200]}")

        body = resp.json()
        code = body.get("code", -1)
        if code == 0:
            return body.get("data") or {}

        # Token 失效：强制刷新后原样重试一次（不占用 tenacity 次数）
        if code in _TOKEN_INVALID_CODES and not _retried_token:
            logger.warning(f"Token 已失效(code={code})，刷新后重试")
            self._invalidate_token()
            return self._request(method, path, payload, params, _retried_token=True)

        raise FeishuAPIError(code, body.get("msg", ""), path)

    # ------------------------------------------------------------ 多维表格读写

    @staticmethod
    def person_field(ids: list[str]) -> list[dict[str, str]]:
        return [{"id": person_id} for person_id in ids]

    def list_records(self, table_id: str, page_size: int = 100) -> Iterator[dict]:
        """分页拉取数据表全部记录，逐条产出 {record_id, fields}。"""
        page_token: Optional[str] = None
        while True:
            params: dict[str, Any] = {"page_size": min(page_size, 500), "user_id_type": "open_id"}
            if page_token:
                params["page_token"] = page_token
            data = self._request(
                "GET",
                f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/records",
                params=params,
            )
            for item in data.get("items") or []:
                yield item
            if not data.get("has_more") or not data.get("page_token"):
                break
            page_token = data["page_token"]

    def create_record(self, table_id: str, fields: dict) -> str:
        """新增单条记录，返回 record_id。"""
        data = self._request(
            "POST",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/records",
            payload={"fields": fields}, params={"user_id_type": "open_id"},
        )
        return data["record"]["record_id"]

    def batch_create_records(self, table_id: str, records: list[dict]) -> list[str]:
        """批量新增记录（单次上限 500 条），返回 record_id 列表。"""
        if not records:
            return []
        record_ids: list[str] = []
        # 官方上限 1000，取 500 更稳妥
        for i in range(0, len(records), 500):
            chunk = records[i : i + 500]
            data = self._request(
                "POST",
                f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/records/batch_create",
                payload={"records": [{"fields": f} for f in chunk]}, params={"user_id_type": "open_id"},
            )
            record_ids.extend(r["record_id"] for r in data.get("records") or [])
        return record_ids

    def update_record(self, table_id: str, record_id: str, fields: dict) -> None:
        """更新单条记录的指定字段（未提及字段保持不变）。"""
        self._request(
            "PUT",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/records/{record_id}",
            payload={"fields": fields}, params={"user_id_type": "open_id"},
        )

    def delete_record(self, table_id: str, record_id: str) -> None:
        """删除单条记录（用于联调数据清理）。"""
        self._request(
            "DELETE",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/records/{record_id}",
        )

    # ------------------------------------------------------------ 表结构管理

    def list_tables(self) -> list[dict]:
        """列出 Base 内全部数据表，返回 [{table_id, name, revision}]。"""
        data = self._request(
            "GET", f"/bitable/v1/apps/{self._app_token}/tables", params={"page_size": 100}
        )
        return data.get("items") or []

    def create_table(self, name: str, fields: list[dict]) -> str:
        """新增数据表，返回新表 table_id。

        fields 每项：{"field_name": 名称, "type": 类型码,
        可选 "property": {"options": [{"name": 选项}...]}}。
        官方文档：POST /bitable/v1/apps/:app_token/tables。
        """
        data = self._request(
            "POST",
            f"/bitable/v1/apps/{self._app_token}/tables",
            payload={"table": {"name": name, "fields": fields}},
        )
        return data["table_id"]

    def list_fields(self, table_id: str) -> list[dict]:
        """拉取数据表全部字段定义。"""
        data = self._request(
            "GET",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/fields",
            params={"page_size": 100},
        )
        return data.get("items") or []

    def create_field(self, table_id: str, field_definition: dict) -> dict:
        """创建一个字段。

        这是表结构迁移使用的通用能力；不改变既有读写 API 的行为。
        ``field_definition`` 形如 ``{"field_name": ..., "type": ..., "property": ...}``。
        """
        data = self._request(
            "POST",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/fields",
            payload=field_definition,
        )
        return data.get("field") or {}

    def update_field(self, table_id: str, field_id: str, field_definition: dict) -> dict:
        """原地更新字段定义，用于受控 schema repair。"""
        data = self._request(
            "PUT",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/fields/{field_id}",
            payload=field_definition,
        )
        return data.get("field") or {}

    def create_select_field(
        self, table_id: str, field_name: str, options: list[str], multi: bool = False
    ) -> dict:
        """新增单选（multi=False）或多选字段，返回字段定义。选项名即传入的字符串。"""
        data = self._request(
            "POST",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/fields",
            payload={
                "field_name": field_name,
                "type": 4 if multi else 3,
                "property": {"options": [{"name": name} for name in options]},
            },
        )
        return data.get("field") or {}

    def add_select_options(self, table_id: str, field_name: str, new_options: list[str]) -> int:
        """向已有单选/多选字段追加选项（旧选项按 id 原样保留，全量回传）。

        Returns:
            本次实际新增的选项数（已存在的选项名会跳过）。
        """
        fields = self.list_fields(table_id)
        target = next((f for f in fields if f["field_name"] == field_name), None)
        if target is None:
            raise FeishuAPIError(-1, f"字段不存在: {field_name}", f"tables/{table_id}/fields")
        if target["type"] not in (3, 4):
            raise FeishuAPIError(-1, f"字段 {field_name} 不是单选/多选类型", f"tables/{table_id}/fields")

        existing = [o["name"] for o in (target.get("property") or {}).get("options") or []]
        to_add = [name for name in new_options if name not in existing]
        if not to_add:
            return 0

        # 更新为全量覆盖：旧选项必须带 id 回传，新选项只给 name
        old_opts = [
            {"id": o["id"], "name": o["name"], "color": o.get("color", 0)}
            for o in (target.get("property") or {}).get("options") or []
        ]
        self._request(
            "PUT",
            f"/bitable/v1/apps/{self._app_token}/tables/{table_id}/fields/{target['field_id']}",
            payload={
                "field_name": field_name,
                "type": target["type"],
                "property": {"options": old_opts + [{"name": name} for name in to_add]},
            },
        )
        return len(to_add)

    # ------------------------------------------------------------ 字段格式辅助

    @staticmethod
    def link_field(record_ids: list[str]) -> list[str]:
        """双向关联字段写入格式：record_id 字符串数组。

        注：官方文档示例为 {"link_record_ids": [...]}，但实际接口校验要求
        纯字符串数组（否则报 code=1254074），已在本项目 Base 上实测验证。
        若你的 Base 反过来只接受对象格式，改本方法返回值即可。
        """
        return list(record_ids)

    @staticmethod
    def url_field(url: str, text: Optional[str] = None) -> dict:
        """超链接字段写入格式。"""
        return {"text": text or url, "link": url}

    @staticmethod
    def multi_url_field(urls: list[str]) -> Optional[dict]:
        """超链接字段写入多个 URL：单对象 + 展示文本换行拼接全部 URL。

        本 Base 的超链接字段为单链接型（实测数组格式报 code=1254068 URLFieldConvFail），
        link 写首个 URL 保证可点击，text 换行拼接全部 URL 保证逐条可见。
        urls 为空返回 None（调用方跳过该字段，保持单元格为空）。
        """
        urls = [u for u in (u.strip() for u in urls) if u]
        if not urls:
            return None
        return {"text": "\n".join(urls), "link": urls[0]}
