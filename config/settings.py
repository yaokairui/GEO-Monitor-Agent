"""环境变量读取与 Pydantic 配置验证。

所有配置从项目根目录的 .env 加载，支持同名环境变量覆盖。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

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

    # ---- 运行参数 ----
    llm_timeout_seconds: int = Field(default=180, alias="LLM_TIMEOUT_SECONDS")
    default_concurrency: int = Field(default=3, alias="DEFAULT_CONCURRENCY")
    log_dir: str = Field(default="logs", alias="LOG_DIR")

    # ---- 跑完自动清理平台历史对话（只删本系统产生的对话） ----
    auto_clean_chats: bool = Field(default=True, alias="AUTO_CLEAN_CHATS")

    def is_key_configured(self, key: str) -> bool:
        """密钥已配置且不是占位符。"""
        return bool(key) and not key.startswith("your_")


@lru_cache
def get_settings() -> Settings:
    """单例配置（进程内缓存）。"""
    return Settings()
