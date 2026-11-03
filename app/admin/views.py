from __future__ import annotations

from datetime import datetime
from html import escape

from app.models.db import NewsItem, PreparedPost, SourceMessage

CATEGORY_LABELS = {
    "OZON_NEWS": "📰 Ozon Новости", "OZON_ANALYTICS": "📊 Аналитика и ниши",
    "OZON_PROMOTION": "📣 Продвижение", "OZON_CASES": "💼 Кейсы", "OZON_PRODUCTS": "🔥 Находки и хиты",
}


def category_label(value: str | None) -> str: return CATEGORY_LABELS.get(value or "", escape(value or "Не выбрана"))

def date(value: datetime | None) -> str: return value.strftime("%d.%m.%Y %H:%M") if value else "не назначено"

def dashboard(data: dict[str, object], dry_run: bool) -> str:
    last = data["last"]
    next_post = data["next"]
    last_line = f"{last.published_at:%H:%M} — {escape(last.channel)}" if isinstance(last, SourceMessage) else "—"
    next_line = f"{date(next_post.scheduled_at)} — {category_label(next_post.destination)}" if isinstance(next_post, PreparedPost) else "нет материалов"
    mode = "🧪 DRY RUN" if dry_run else "🚀 публикация включена"
    return (f"🤖 <b>Ozon News Control</b>\n\nСтатус: 🟢 работает\nРежим: {mode}\n\n"
            f"📥 Новых материалов: <b>{data['incoming']}</b>\n📝 На проверке: <b>{data['review']}</b>\n📅 В очереди: <b>{data['queued']}</b>\n"
            f"✅ Сегодня опубликовано: <b>{data['published']}</b>\n⚠️ Ошибок: <b>{data['errors']}</b>\n\n"
            f"Последняя новость:\n{last_line}\n\nСледующая публикация:\n{next_line}")


def news_card(news: NewsItem, source: SourceMessage | None, post: PreparedPost | None) -> str:
    source_name = escape(source.channel) if source else "—"
    source_date = date(source.published_at) if source else "—"
    summary = escape(news.summary or "Нет краткого описания.")
    draft = escape((post.text if post else "Черновик ещё не создан.")[:1200])
    return (f"📰 <b>Материал #{news.id}</b>\n\n<b>{escape(news.title or 'Без заголовка')}</b>\n\n🏷 {category_label(news.category)}\n"
            f"🔥 <b>{news.importance}/10</b>\n📡 {source_name}\n🕒 {source_date}\n🤖 AI confidence: <b>{news.confidence:.0%}</b>\n"
            f"\n────────────\n<b>Краткое содержание</b>\n{summary}\n\n<b>Черновик поста</b>\n{draft}\n"
            f"\n────────────\n🔗 <a href=\"{escape(source.telegram_url) if source else ''}\">Источник</a>")


def post_card(post: PreparedPost, news: NewsItem | None, source: SourceMessage | None) -> str:
    source_name = escape(source.channel) if source else "—"
    preview = escape(post.text[:2500]) + ("…" if len(post.text) > 2500 else "")
    score = f"🔥 {news.importance}/10\n" if news else ""
    return (f"📝 <b>Пост #{post.id}</b>\n\n<b>{escape(post.title)}</b>\n\n🏷 {category_label(post.destination)}\n"
            f"📅 {date(post.scheduled_at)}\n📡 {source_name}\n{score}Статус: <code>{escape(post.status)}</code>\n"
            f"\n────────────\n{preview}")
