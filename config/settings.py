"""环境变量读取与 Pydantic 配置验证。

所有配置从项目根目录的 .env 加载，支持同名环境变量覆盖。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from loguru import logger
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """全局配置。字段名与 .env 键一一对应（大小写不敏感）。"""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- 飞书 ----
    feishu_app_id: str = Field(..., alias="FEISHU_APP_ID")
    feishu_app_secret: str = Field(..., alias="FEISHU_APP_SECRET")
    feishu_app_token: str = Field(..., alias="FEISHU_APP_TOKEN")
    feishu_prompt_table_id: str = Field(..., alias="FEISHU_PROMPT_TABLE_ID")
    feishu_record_table_id: str = Field(..., alias="FEISHU_RECORD_TABLE_ID")
    feishu_source_table_id: str = Field(..., alias="FEISHU_SOURCE_TABLE_ID")
    feishu_max_retry: int = Field(default=3, alias="FEISHU_MAX_RETRY")

    # ---- 回写后端（飞书 / 企微智能表格） ----
    # feishu=只写飞书；wecom=只写企微；both=双写（互为对照，飞书为准）
    write_backend: str = Field(default="feishu", alias="WRITE_BACKEND")
    # 企微「接收外部数据」Webhook，含敏感 key，只放 .env，绝不入库
    wecom_record_webhook: str = Field(default="", alias="WECOM_RECORD_WEBHOOK")
    wecom_source_webhook: str = Field(default="", alias="WECOM_SOURCE_WEBHOOK")
    # 字段映射与顺序号状态（相对项目根目录；字段映射可入库，状态文件不可）
    wecom_fields_file: str = Field(default="config/wecom_fields.json", alias="WECOM_FIELDS_FILE")
    wecom_seq_file: str = Field(default="config/.wecom_seq.json", alias="WECOM_SEQ_FILE")

    # ---- 企微只读通道（corpid/secret 换 access_token，token 只存内存） ----
    # feishu=从飞书读（默认，也是回退值）；wecom=从企微智能表格读
    read_source: str = Field(default="feishu", alias="READ_SOURCE")
    wecom_corpid: str = Field(default="", alias="WECOM_CORPID")
    wecom_corpsecret: str = Field(default="", alias="WECOM_CORPSECRET")

    # ---- 大模型密钥（占位符视为未配置） ----
    deepseek_api_key: str = Field(default="", alias="DEEPSEEK_API_KEY")
    doubao_api_key: str = Field(default="", alias="DOUBAO_API_KEY")
    kimi_api_key: str = Field(default="", alias="KIMI_API_KEY")

    # ---- 模型与接入点 ----
    deepseek_model: str = Field(default="deepseek-v4-flash", alias="DEEPSEEK_MODEL")
    doubao_base_url: str = Field(default="https://ark.cn-beijing.volces.com/api/v3", alias="DOUBAO_BASE_URL")
    doubao_model: str = Field(default="doubao-seed-1-6-250615", alias="DOUBAO_MODEL")
    kimi_base_url: str = Field(default="https://api.moonshot.cn/v1", alias="KIMI_BASE_URL")
    kimi_model: str = Field(default="kimi-latest", alias="KIMI_MODEL")

    # ---- Jev semantic decision layer ----
    typesafe_api_key: str = Field(default="", alias="TYPESAFE_API_KEY")
    jev_model: str = Field(default="jev-latest", alias="JEV_MODEL")
    jev_enabled: bool = Field(default=False, alias="JEV_ENABLED")

    # Content strategy generation is opt-in and reuses the existing OpenAI-compatible provider keys.
    geo_strategy_ai_enabled: bool = Field(default=False, alias="GEO_STRATEGY_AI_ENABLED")
    geo_strategy_provider: str = Field(default="", alias="GEO_STRATEGY_PROVIDER")
    geo_strategy_input_usd_per_1m_tokens: float | None = Field(default=None, alias="GEO_STRATEGY_INPUT_USD_PER_1M_TOKENS")
    geo_strategy_output_usd_per_1m_tokens: float | None = Field(default=None, alias="GEO_STRATEGY_OUTPUT_USD_PER_1M_TOKENS")

    # ---- 运行参数 ----
    llm_timeout_seconds: int = Field(default=180, alias="LLM_TIMEOUT_SECONDS")
    default_concurrency: int = Field(default=3, alias="DEFAULT_CONCURRENCY")
    log_dir: str = Field(default="logs", alias="LOG_DIR")

    # ---- 跑完自动清理平台历史对话（只删本系统产生的对话） ----
    auto_clean_chats: bool = Field(default=True, alias="AUTO_CLEAN_CHATS")

    def is_key_configured(self, key: str) -> bool:
        """密钥已配置且不是占位符。"""
        return bool(key) and not key.startswith("your_")

    def parse_backends(self) -> set[str]:
        """把 WRITE_BACKEND 解析成后端集合。

        支持 feishu / wecom / both，以及逗号或加号连接的组合写法
        （如 "feishu,wecom"）。非法值按 feishu 处理。
        """
        raw = (self.write_backend or "feishu").strip().lower()
        wanted = [p.strip() for p in raw.replace("+", ",").split(",") if p.strip()]

        valid: set[str] = set()
        unknown: set[str] = set()
        for part in wanted:
            if part == "both":
                valid |= {"feishu", "wecom"}
            elif part in {"feishu", "wecom"}:
                valid.add(part)
            else:
                unknown.add(part)

        if unknown:
            logger.warning(f"WRITE_BACKEND 含未知后端 {sorted(unknown)}，已忽略")
        if not valid:
            logger.warning(f"WRITE_BACKEND={self.write_backend!r} 无法识别，回退为 feishu")
            return {"feishu"}
        return valid

    def parse_read_source(self) -> str:
        """把 READ_SOURCE 归一化成 feishu / wecom；非法值一律回落 feishu。

        回落飞书是刻意的：读取源切换失败时改回这个变量就能秒级回退。
        """
        raw = (self.read_source or "feishu").strip().lower()
        if raw in ("feishu", "wecom"):
            return raw
        if raw:
            logger.warning(f"READ_SOURCE={self.read_source!r} 无法识别，回退为 feishu")
        return "feishu"


@lru_cache
def get_settings() -> Settings:
    """单例配置（进程内缓存）。"""
    return Settings()
