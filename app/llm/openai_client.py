from __future__ import annotations

import asyncio
import json

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.llm.base import LLMClient
from app.llm.prompts import ANALYZE_NEWS_PROMPT, GENERATE_POST_PROMPT
from app.models.schemas import GeneratedPost, NewsAnalysis
from app.utils.text import truncate_preserving_words


class OpenAIClient(LLMClient):
    def __init__(self, api_key: str, model: str, delay_ms: int = 500, base_url: str | None = None) -> None:
        options = {"api_key": api_key}
        if base_url:
            options["base_url"] = base_url
        # A gateway that stops responding must not freeze the control panel.
        options.update(timeout=45.0, max_retries=0)
        self.client, self.model, self.delay = AsyncOpenAI(**options), model, delay_ms / 1000

    _RETRYABLE = retry_if_exception_type((APIConnectionError, APITimeoutError, RateLimitError))

    @retry(stop=stop_after_attempt(2), wait=wait_exponential(min=1, max=5), retry=_RETRYABLE)
    async def analyze_news(self, news: str, source: str, source_url: str, source_priority: int, system_prompt: str | None = None) -> NewsAnalysis:
        prompt = f"SOURCE: {source}\nSOURCE URL: {source_url}\nSOURCE PRIORITY: {source_priority}\nORIGINAL TEXT:\n{truncate_preserving_words(news)}"
        response = await self.client.chat.completions.create(model=self.model, response_format={"type": "json_object"}, messages=[{"role":"system","content":system_prompt or ANALYZE_NEWS_PROMPT},{"role":"user","content":prompt}])
        await asyncio.sleep(self.delay)
        return NewsAnalysis.model_validate_json(response.choices[0].message.content or "{}")

    @retry(stop=stop_after_attempt(2), wait=wait_exponential(min=1, max=5), retry=_RETRYABLE)
    async def generate_post(self, news: NewsAnalysis, source_url: str, system_prompt: str | None = None) -> GeneratedPost:
        payload = json.dumps({"category":news.category,"title":news.title,"facts":news.facts,"source_url":source_url}, ensure_ascii=False)
        response = await self.client.chat.completions.create(model=self.model, response_format={"type": "json_object"}, messages=[{"role":"system","content":system_prompt or GENERATE_POST_PROMPT},{"role":"user","content":payload}])
        await asyncio.sleep(self.delay)
        raw = response.choices[0].message.content or "{}"
        try:
            return GeneratedPost.model_validate_json(raw)
        except Exception as original_error:
            # Some OpenAI-compatible gateways use post/content instead of text.
            try:
                data = json.loads(raw)
                text = data.get("text") or data.get("post") or data.get("post_text") or data.get("content")
                if isinstance(text, str) and text.strip():
                    title = data.get("title") or news.title or next((line.strip() for line in text.splitlines() if line.strip()), "Новости Ozon")
                    return GeneratedPost(title=str(title)[:512], text=text.strip())
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
            raise original_error


class MockLLMClient(LLMClient):
    async def analyze_news(self, news: str, source: str, source_url: str, source_priority: int, system_prompt: str | None = None) -> NewsAnalysis:
        return NewsAnalysis(relevant=True, category="OZON_NEWS", importance=5, confidence=0.85, reason="Mock analysis", title="Новости Ozon", facts=[news[:500]])
    async def generate_post(self, news: NewsAnalysis, source_url: str, system_prompt: str | None = None) -> GeneratedPost:
        facts = "\n".join(f"• {fact}" for fact in news.facts)
        return GeneratedPost(title=news.title or "Новости Ozon", text=f"📦 {news.title or 'Новости Ozon'}\n\n🔎 Что изменилось:\n{facts}")
