"""Kimi / Moonshot 采集器（OpenAI 兼容，kimi-k3 + 内置 $web_search 联网）。

$web_search 为服务端执行的内置工具：模型返回 finish_reason=tool_calls 后，
需把工具调用原样以 role=tool 消息回传并续接对话，搜索结果由 Kimi 服务端
注入后模型再产出最终回答（官方《联网搜索》文档约定的两段式流程）。
联网开关（web_search）控制是否挂载 $web_search；kimi-k3 为始终推理模型，
无独立深度思考开关，deep_mode 仅作记录。模型不支持时自动降级为普通对话。
"""

from __future__ import annotations

import threading
import time

import openai
from loguru import logger
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam

from collectors.base import BaseCollector, CollectResult

_WEB_SEARCH_TOOL = {
    "type": "builtin_function",
    "function": {"name": "$web_search"},
}


class KimiCollector(BaseCollector):
    platform = "Kimi"
    implementation_id = "kimi-api/v1"

    def __init__(self, api_key: str, model: str, base_url: str, timeout: int = 180):
        super().__init__(api_key, model, timeout)
        # Kimi 免费档：组织并发上限 1、RPM 上限 3。同实例调用串行 + 限速，
        # 否则会被 429 限流（并发锁保证多线程下同样生效）
        self._serial_lock = threading.Lock()
        self._min_interval = 21.0  # 秒，对应 3 RPM 留余量
        self._last_call_at = 0.0
        self._client = OpenAI(
            base_url=base_url, api_key=api_key, timeout=timeout, max_retries=2
        )

    def collect(
        self, prompt: str, deep_mode: bool = False, web_search: bool = False
    ) -> CollectResult:
        messages: list[ChatCompletionMessageParam] = [
            {"role": "user", "content": prompt}
        ]  # type: ignore[misc]
        # 锁只在「获取限速配额」这一小段持有（_create_with_retry 内部），
        # 绝不跨越整个网络请求，否则一次慢请求会拖死其他所有线程。
        try:
            answer, effective_model = self._chat(messages, with_search=web_search)
            search_succeeded = web_search
        except Exception:
            if not web_search:
                raise
            # 模型/接入点不支持内置搜索工具时降级为普通对话
            answer, effective_model = self._chat(messages, with_search=False)
            search_succeeded = False

        if web_search:
            # 联网搜索的引用由服务端注入、不落在回答文本里，追加一轮把信源逼出来，
            # 供下游 extract_sources 提取（无引用时模型会回答「无引用」）。
            citations = self._ask_citations(messages, answer)
            if citations:
                answer = f"{answer}\n\n【引用信源】\n{citations}"

        result = CollectResult(
            platform=self.platform,
            model=self.model,
            answer=answer,
            deep_mode=deep_mode,
            web_search=web_search,
            effective_model=effective_model,
            collector_implementation_id=self.implementation_id,
            effective_web_search=True if search_succeeded else None,
        )
        if result.capture_status != "completed":
            result.effective_model = None
            result.effective_deep_mode = None
            result.effective_web_search = None
        return result

    def _ask_citations(
        self, messages: list[ChatCompletionMessageParam], answer: str
    ) -> str:
        """基于上一轮回答追问信源列表，返回 Markdown 链接文本或空串。"""
        history: list[ChatCompletionMessageParam] = list(messages)
        history.append({"role": "assistant", "content": answer})  # type: ignore[dict-item]
        history.append(
            {
                "role": "user",
                "content": "请仅以 Markdown 链接列表（[标题](URL)）列出你上一条回答所参考的信源，不要输出其他文字；若未参考任何网页信源，只回复：无引用",
            }  # type: ignore[dict-item]
        )
        try:
            citations, _ = self._chat(history, with_search=True)
            return citations
        except Exception as exc:  # noqa: BLE001 - 可选信源追问失败需保留主回答
            # 追问失败不影响主回答采集，记日志后降级为无信源
            logger.warning(f"[Kimi] 信源追问失败，本轮无信源数据: {exc}")
            return ""

    def _chat(
        self, messages: list[ChatCompletionMessageParam], with_search: bool
    ) -> tuple[str, str | None]:
        """发送对话；返回最终回答及该回答响应中的模型标识。"""
        history: list[ChatCompletionMessageParam] = list(messages)
        kwargs: dict = {
            "model": self.model,
            "messages": history,
            # kimi-k3 为始终推理模型，仅接受 temperature=1，故不传（走官方默认）
        }
        if with_search:
            kwargs["tools"] = [_WEB_SEARCH_TOOL]

        # 官方流程：finish_reason=tool_calls 时，assistant 消息原样回传，
        # tool 消息带 name + 原样 arguments（服务端已搜索），循环直到 stop
        for _ in range(5):
            resp = self._create_with_retry(kwargs)
            choice = resp.choices[0]
            if choice.finish_reason != "tool_calls" or not choice.message.tool_calls:
                model = getattr(resp, "model", None)
                effective_model = (
                    model.strip() if isinstance(model, str) and model.strip() else None
                )
                return choice.message.content or "", effective_model
            history.append(choice.message)  # type: ignore[arg-type]
            for tc in choice.message.tool_calls:
                history.append(
                    {  # type: ignore[dict-item]
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.function.name,
                        "content": tc.function.arguments,
                    }
                )
            kwargs["messages"] = history
        raise RuntimeError("Kimi $web_search 循环超过 5 轮仍未产出最终回答")

    def _create_with_retry(self, kwargs: dict, attempts: int = 5):
        """限速与瞬时故障自愈。锁粒度说明：serial_lock 只保护「限速等待 + 发请求」，
        请求超时 120s（连接建立+首包超时）、重试 1 次，最坏持有锁约 4 分钟，
        之后必然把锁让给其他线程，不会永久卡死。"""
        for i in range(attempts):
            with self._serial_lock:
                wait = self._min_interval - (time.monotonic() - self._last_call_at)
                if wait > 0:
                    time.sleep(wait)
                try:
                    resp = self._client.with_options(
                        timeout=120, max_retries=1
                    ).chat.completions.create(**kwargs)
                    self._last_call_at = time.monotonic()
                    return resp
                except openai.RateLimitError:
                    self._last_call_at = time.monotonic()
                    if i == attempts - 1:
                        raise
                    lock_sleep = 25.0
                except openai.BadRequestError as exc:
                    self._last_call_at = time.monotonic()
                    if "tokenization failed" not in str(exc) or i == attempts - 1:
                        raise
                    lock_sleep = 2.0 * (i + 1)
            time.sleep(lock_sleep)
