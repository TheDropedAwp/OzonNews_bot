from __future__ import annotations

import base64
from abc import ABC, abstractmethod
from pathlib import Path
from uuid import uuid4

import httpx
from loguru import logger
from openai import AsyncOpenAI

from app.config import Settings
from app.models.schemas import NewsAnalysis


class ImageClient(ABC):
    @abstractmethod
    async def prepare(self, analysis: NewsAnalysis, post_text: str, source_path: str | None) -> tuple[str | None, str | None]: ...


class OpenAIImageClient(ImageClient):
    def __init__(self, settings: Settings) -> None:
        options: dict[str, object] = {"api_key": settings.llm_api_key, "timeout": 60.0, "max_retries": 1}
        if settings.llm_base_url: options["base_url"] = settings.llm_base_url
        self.client, self.settings = AsyncOpenAI(**options), settings

    def prompt(self, analysis: NewsAnalysis) -> str:
        facts = "; ".join(analysis.facts[:4])
        return ("Editorial Telegram illustration for a Russian marketplace news post. "
                f"Topic: {analysis.title or 'Marketplace news'}. Confirmed context: {facts}. "
                "Clean modern commercial editorial aesthetic, relevant Ozon/marketplace visual metaphors, "
                "readable at mobile size. No text, no numbers, no logos, no watermark. "
                "Create the image entirely from this brief; do not use source images. "
                "The final image must contain no lettering, channel name, username, watermark, logo, "
                "interface, screenshot, or other branding.")

    async def prepare(self, analysis: NewsAnalysis, post_text: str, source_path: str | None) -> tuple[str | None, str | None]:
        """Create a clean illustration; source media is never published or edited."""
        if not self.settings.generate_images:
            return None, None
        try:
            result = await self.client.images.generate(model=self.settings.image_model, prompt=self.prompt(analysis), size="1024x1024")
            return await self._save(result), "generated"
        except Exception as error:
            logger.warning("Image generation failed; publishing this post without an image: {}", type(error).__name__)
            return None, "generation_failed"

    async def _save(self, result: object) -> str | None:
        data = result.data[0]  # type: ignore[attr-defined]
        directory = Path("data") / "post_images"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{uuid4().hex}.png"
        if getattr(data, "b64_json", None):
            path.write_bytes(base64.b64decode(data.b64_json))
        elif getattr(data, "url", None):
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(data.url)
                response.raise_for_status()
                path.write_bytes(response.content)
        else:
            return None
        return str(path)


class PassthroughImageClient(ImageClient):
    async def prepare(self, analysis: NewsAnalysis, post_text: str, source_path: str | None) -> tuple[str | None, str | None]:
        return None, None


def build_image_client(settings: Settings) -> ImageClient:
    if settings.image_provider.lower() == "openai" and settings.llm_api_key:
        return OpenAIImageClient(settings)
    return PassthroughImageClient()
