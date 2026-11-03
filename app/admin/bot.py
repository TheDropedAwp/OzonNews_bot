from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from html import escape
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from loguru import logger

from app.admin.api import BotApi
from app.admin.pagination import Paginator
from app.admin.services.admin_service import AdminService
from app.admin.states import AdminState
from app.admin.views import CATEGORY_LABELS, category_label, dashboard as dashboard_view, news_card, post_card
from app.config import FileConfig, Settings
from app.repositories.admin import get_state, set_state


class AdminBot:
    """Compact callback router; business operations live in AdminService."""
    def __init__(self, token: str, admin_ids: set[int], service: AdminService, settings: Settings, config: FileConfig, check_news: Callable[[int, Callable[[dict[str, object]], Awaitable[None]]], Awaitable[dict[str, int]]] | None = None, on_model_change: Callable[[str], Awaitable[None]] | None = None) -> None:
        self.api, self.admin_ids, self.service, self.settings, self.config = BotApi(token), admin_ids, service, settings, config
        self.offset, self.check_news, self._last_progress, self.on_model_change = 0, check_news, 0.0, on_model_change
        self._check_task: asyncio.Task[None] | None = None
        self._background_tasks: set[asyncio.Task[None]] = set()

    def allowed(self, user_id: int | None) -> bool: return bool(user_id and user_id in self.admin_ids)
    def nav(self) -> list[list[tuple[str, str]]]: return [[("⬅️ Назад", "nav:h"), ("🏠 Главное меню", "nav:h")]]
    def main_keys(self) -> dict[str, Any]:
        return self.api.keyboard([[("📥 Входящие", "nav:i:1"), ("📅 Очередь", "nav:q:1")], [("🔎 Проверить новости", "nav:chk"), ("✅ Опубликованные", "nav:p:1")], [("📊 Статистика", "nav:s"), ("📡 Источники", "nav:src")], [("📣 Каналы публикации", "nav:dst"), ("🗓 Расписание", "nav:sch")], [("⚙️ Настройки", "nav:set"), ("🩺 Система", "nav:sys")], [("🔄 Обновить", "nav:h")]])

    async def render(self, chat_id: int, message_id: int | None, text: str, keys: dict[str, Any]) -> None:
        if message_id:
            try:
                await self.api.edit(chat_id, message_id, text, keys); return
            except Exception as error:
                logger.debug("Cannot edit admin panel message: {}", error)
        await self.api.send(chat_id, text, keys)

    async def home(self, chat_id: int, message_id: int | None = None) -> None:
        await self.render(chat_id, message_id, dashboard_view(await self.service.dashboard(), self.settings.dry_run), self.main_keys())

    async def inbox(self, chat_id: int, message_id: int | None, page: int) -> None:
        entries = await self.service.list_news("incoming"); view = Paginator(entries, page).get()
        lines = ["📥 <b>Входящие материалы</b>"]
        rows: list[list[tuple[str, str]]] = []
        for entry in view.items:
            lines.append(f"\n🔥 <b>{entry.importance}/10</b> · {category_label(entry.category)}\n{escape(entry.title or 'Без заголовка')[:60]}")
            rows.append([(f"Открыть #{entry.id}", f"n:{entry.id}")])
        if not view.items: lines.append("\nНовых материалов нет.")
        rows.append([("⬅️", f"nav:i:{max(1, view.current - 1)}"), (f"{view.current} / {view.total}", "noop"), ("➡️", f"nav:i:{min(view.total, view.current + 1)}")])
        rows.extend(self.nav())
        await self.render(chat_id, message_id, "\n".join(lines), self.api.keyboard(rows))

    async def queue(self, chat_id: int, message_id: int | None, page: int, status: str = "queued") -> None:
        entries = await self.service.list_posts(status); view = Paginator(entries, page).get()
        title = "📅 <b>Очередь публикаций</b>" if status == "queued" else "✅ <b>Опубликованные</b>"
        lines = [title]
        rows: list[list[tuple[str, str]]] = []
        for entry in view.items:
            icon = "✅" if entry.status == "published" else "📝"
            lines.append(f"\n{icon} {escape(entry.title)[:58]}\n{date_text(entry.scheduled_at or entry.published_at)} · {category_label(entry.destination)}")
            rows.append([(f"Открыть #{entry.id}", f"p:{entry.id}")])
        if not view.items: lines.append("\nМатериалов нет.")
        code = "q" if status == "queued" else "p"
        rows.append([("⬅️", f"nav:{code}:{max(1, view.current - 1)}"), (f"{view.current} / {view.total}", "noop"), ("➡️", f"nav:{code}:{min(view.total, view.current + 1)}")])
        rows.extend(self.nav())
        await self.render(chat_id, message_id, "\n".join(lines), self.api.keyboard(rows))

    async def show_news(self, chat_id: int, message_id: int | None, news_id: int) -> None:
        news, source, post = await self.service.news_card(news_id)
        if not news: await self.home(chat_id, message_id); return
        rows = [[("✅ Одобрить", f"ap:{news_id}"), ("❌ Отклонить", f"rj:{news_id}")], [("✏️ Редактировать", f"ed:{post.id}"), ("🏷 Категория", f"cat:{post.id}")] if post else [], [("🔗 Открыть источник", source.telegram_url, "url")] if source else [], *self.nav()]
        await self.render(chat_id, message_id, news_card(news, source, post), self.api.keyboard(rows))

    async def show_post(self, chat_id: int, message_id: int | None, post_id: int) -> None:
        post, news, source = await self.service.post_card(post_id)
        if not post: await self.home(chat_id, message_id); return
        editable = post.status in {"queued", "needs_review", "review"} and not post.published_at
        rows: list[list[tuple[str, str] | tuple[str, str, str]]] = []
        if editable:
            rows += [[("🚀 Опубликовать сейчас", f"pub:{post.id}"), ("✏️ Редактировать", f"ed:{post.id}")], [("📅 Перенести", f"tm:{post.id}"), ("🏷 Категория", f"cat:{post.id}")], [("🗑 Удалить", f"del:{post.id}")]]
        if len(post.text) > 2500: rows.append([("📖 Полный текст", f"full:{post.id}")])
        if source: rows.append([("🔗 Источник", source.telegram_url, "url")])
        rows.extend(self.nav())
        await self.render(chat_id, message_id, post_card(post, news, source), self.api.keyboard(rows))

    async def confirm_reject(self, chat_id: int, message_id: int, news_id: int) -> None:
        keys = self.api.keyboard([[("🗑 Неинтересно", f"r:{news_id}:boring"), ("📢 Реклама", f"r:{news_id}:ad")], [("♻️ Дубликат", f"r:{news_id}:duplicate"), ("❓ Недостоверно", f"r:{news_id}:unverified")], [("↩️ Отмена", f"n:{news_id}")]])
        await self.render(chat_id, message_id, "<b>Отклонить материал?</b>\n\nВыберите причину:", keys)

    async def confirm_publish(self, chat_id: int, message_id: int, post_id: int) -> None:
        keys = self.api.keyboard([[("🚀 Опубликовать", f"po:{post_id}"), ("↩️ Отмена", f"p:{post_id}")]])
        await self.render(chat_id, message_id, "<b>Опубликовать этот пост прямо сейчас?</b>", keys)

    async def time_menu(self, chat_id: int, message_id: int, post_id: int) -> None:
        now = datetime.now(ZoneInfo(self.settings.timezone)); values = []
        for offset in range(1, 7):
            slot = await self.service.next_slot("", now + timedelta(minutes=offset - 1))
            values.append(slot)
            now = slot + timedelta(minutes=1)
        rows = [[(value.strftime("%d.%m %H:%M"), f"ts:{post_id}:{value.strftime('%Y%m%d%H%M')}")] for value in values]
        rows += [[("🕒 Другое время", f"tc:{post_id}")], [("⬅️ Назад", f"p:{post_id}")]]
        await self.render(chat_id, message_id, "<b>Когда опубликовать?</b>", self.api.keyboard(rows))

    async def category_menu(self, chat_id: int, message_id: int, post_id: int) -> None:
        rows = [[(label, f"ct:{post_id}:{code}")] for code, label in CATEGORY_LABELS.items()] + [[("⬅️ Назад", f"p:{post_id}")]]
        await self.render(chat_id, message_id, "<b>Выберите категорию:</b>", self.api.keyboard(rows))

    async def sources(self, chat_id: int, message_id: int | None) -> None:
        entries = await self.service.list_sources()
        lines = ["📡 <b>Источники</b>"]
        rows: list[list[tuple[str, str]]] = []
        for source in entries[:20]:
            icon = "🟢" if source.enabled else "🔴"
            lines.append(f"\n{icon} <b>{escape(source.username)}</b>\n<code>{escape(source.source_type)}</code> · priority {source.priority}")
            rows.append([(f"Открыть @{source.username}", f"sc:{source.username}")])
        rows += [[("➕ Добавить источник", "sa")], *self.nav()]
        await self.render(chat_id, message_id, "\n".join(lines), self.api.keyboard(rows))

    async def source_card(self, chat_id: int, message_id: int, username: str) -> None:
        source = next((item for item in await self.service.list_sources() if item.username == username), None)
        if not source: await self.sources(chat_id, message_id); return
        icon, action = ("🟢", "Выключить") if source.enabled else ("🔴", "Включить")
        text = f"📡 <b>@{escape(source.username)}</b>\n\nСтатус: {icon} {'включён' if source.enabled else 'выключен'}\nТип: <code>{escape(source.source_type)}</code>\nPriority: <b>{source.priority}</b>"
        rows = [[(action, f"st:{source.username}"), ("➖ Priority", f"sp:{source.username}:-1"), ("➕ Priority", f"sp:{source.username}:1")], *self.nav()]
        await self.render(chat_id, message_id, text, self.api.keyboard(rows))

    async def schedule(self, chat_id: int, message_id: int | None) -> None:
        rows = [[(label, f"sh:{category}")] for category, label in CATEGORY_LABELS.items()] + self.nav()
        await self.render(chat_id, message_id, "🗓 <b>Расписание</b>\n\nВыберите категорию.", self.api.keyboard(rows))

    async def schedule_category(self, chat_id: int, message_id: int, category: str) -> None:
        slots = await self.service.slots(category); limit = await self.service.daily_limit(category)
        text = f"🗓 <b>{category_label(category)}</b>\n\nСлоты:\n" + ("\n".join(f"• {slot.time}" for slot in slots) or "нет") + f"\n\nДневной лимит: <b>{limit}</b>"
        rows: list[list[tuple[str, str]]] = [[(f"🗑 {slot.time}", f"sd:{slot.id}")] for slot in slots]
        rows += [[("➕ Добавить слот", f"sadd:{category}")], [("➖ Лимит", f"lim:{category}:-1"), ("➕ Лимит", f"lim:{category}:1")], [("⬅️ Назад", "nav:sch"), ("🏠 Главное меню", "nav:h")]]
        await self.render(chat_id, message_id, text, self.api.keyboard(rows))

    async def settings_view(self, chat_id: int, message_id: int) -> None:
        auto = await self.service.auto_approval()
        model = await self.service.active_model()
        mode = "ВКЛ — черновики сразу попадают в очередь" if auto else "ВЫКЛ — требуется одобрение администратора"
        text = f"⚙️ <b>Настройки</b>\n\n🚀 Реальная публикация включена\n📝 Автоочередь: <b>{mode}</b>\n🤖 Provider: <code>{escape(self.settings.llm_provider)}</code>\n🧠 Model: <code>{escape(model)}</code>"
        button = "🛑 Включить подтверждение" if auto else "✅ Отключить подтверждение"
        rows = [[(button, "aa")], [("🧠 Изменить модель", "mdl")], [("✍️ Стиль постов", "pr:generate"), ("🔎 Отбор новостей", "pr:analyze")], [("🔢 Лимиты", "nav:sch")], *self.nav()]
        await self.render(chat_id, message_id, text, self.api.keyboard(rows))

    async def prompt_view(self, chat_id: int, message_id: int, kind: str) -> None:
        prompt, customized = await self.service.prompt(kind)
        label = "Стиль и рерайт постов" if kind == "generate" else "Правила отбора новостей"
        state = "пользовательский" if customized else "стандартный"
        preview = escape(prompt[:3300])
        if len(prompt) > 3300:
            preview += "\n…"
        rows = [[("✏️ Изменить", f"pe:{kind}"), ("↩️ По умолчанию", f"pd:{kind}")], [("⬅️ Настройки", "nav:set")]]
        await self.render(chat_id, message_id, f"✍️ <b>{label}</b>\n\nАктивен: <b>{state}</b>\n\n<pre>{preview}</pre>", self.api.keyboard(rows))

    async def model_menu(self, chat_id: int, message_id: int) -> None:
        current = await self.service.active_model()
        rows = [[(f"{'✅ ' if model == current else ''}{label}", f"ms:{model}")] for model, label in self.service.MODEL_CHOICES.items()]
        rows.append([("⬅️ Назад", "nav:set")])
        await self.render(chat_id, message_id, f"🧠 <b>Выбор модели</b>\n\nТекущая: <code>{escape(current)}</code>", self.api.keyboard(rows))

    async def check_news_menu(self, chat_id: int, message_id: int) -> None:
        rows = [[("1 час", "ck:1"), ("5 часов", "ck:5")], [("10 часов", "ck:10"), ("24 часа", "ck:24")], [("48 часов", "ck:48")], *self.nav()]
        await self.render(chat_id, message_id, "🔎 <b>Проверить новости</b>\n\nЗа какой период загрузить новые сообщения из подключённых источников?", self.api.keyboard(rows))

    async def render_check_progress(self, chat_id: int, message_id: int, data: dict[str, object]) -> None:
        now = monotonic()
        if now - self._last_progress < 1.0:
            return
        self._last_progress = now
        if data["stage"] == "reading":
            text = ("⏳ <b>Проверяю источники…</b>\n\n"
                    f"Канал: <code>{escape(str(data.get('channel', '—')))}</code>\n"
                    f"Источники: <b>{data.get('channels_done', 0)} / {data.get('channels_total', 0)}</b>\n"
                    f"Проверено сообщений: <b>{data.get('checked', 0)}</b>\n"
                    f"Новых сохранено: <b>{data.get('stored', 0)}</b>")
        else:
            text = ("🤖 <b>Обрабатываю новые материалы…</b>\n\n"
                    f"Материал: <b>{data.get('current', 0)} / {data.get('total', 0)}</b>\n"
                    f"Канал: <code>{escape(str(data.get('channel', '—')))}</code>\n"
                    f"Добавлено в очередь: <b>{data.get('queued', 0)}</b>\n"
                    f"Отклонено/дубли: <b>{data.get('rejected', 0)}</b>\n"
                    f"Ошибок обработки: <b>{data.get('failed', 0)}</b>")
        await self.render(chat_id, message_id, text, self.api.keyboard(self.nav()))

    async def run_check_job(self, chat_id: int, message_id: int, hours: int) -> None:
        try:
            progress = lambda data: self.render_check_progress(chat_id, message_id, data)
            result = await self.check_news(hours, progress) if self.check_news else None
            if result:
                text = ("✅ <b>Проверка завершена</b>\n\n"
                    f"Новых сообщений: <b>{result['stored']}</b>\nОбработано: <b>{result['processed']}</b>\n"
                    f"В очереди: <b>{result['queued']}</b>\nВосстановлено черновиков: <b>{result.get('recovered', 0)}</b>\n"
                    f"Отклонено/дубли: <b>{result['rejected']}</b>\nОшибок обработки: <b>{result['failed']}</b>")
                await self.render(chat_id, message_id, text, self.api.keyboard([[("📥 Открыть входящие", "nav:i:1")], *self.nav()]))
        except Exception as error:
            logger.exception("Manual news check failed")
            await self.render(chat_id, message_id, "❌ <b>Проверка остановлена</b>\n\nОшибка сохранена в разделе «Система». Можно запустить проверку повторно.", self.api.keyboard([[("🔎 Проверить снова", "nav:chk")], *self.nav()]))
        finally:
            self._check_task = None

    async def destinations(self, chat_id: int, message_id: int | None) -> None:
        channels = await self.service.list_destinations()
        lines = ["📣 <b>Каналы публикации</b>", "\nДобавьте бота в канал как администратора — он появится здесь и попросит выбрать тематику."]
        rows: list[list[tuple[str, str]]] = []
        for channel in channels:
            state = "🟢" if channel.enabled else "🟡"
            theme = category_label(channel.category) if channel.category else "тема не выбрана"
            lines.append(f"\n{state} <b>{escape(channel.title or str(channel.chat_id))}</b>\n{theme}")
            rows.append([(f"Открыть: {channel.title[:25] or channel.chat_id}", f"dc:{channel.chat_id}")])
        if not channels: lines.append("\nПока нет добавленных каналов.")
        rows.extend(self.nav())
        await self.render(chat_id, message_id, "\n".join(lines), self.api.keyboard(rows))

    async def destination_card(self, chat_id: int, message_id: int, destination_id: int) -> None:
        channel = await self.service.destination(destination_id)
        if not channel: await self.destinations(chat_id, message_id); return
        status = "🟢 публикация включена" if channel.enabled else "🟡 публикация выключена"
        text = (f"📣 <b>{escape(channel.title or str(channel.chat_id))}</b>\n\n{status}\n"
                f"Тематика: {category_label(channel.category) if channel.category else 'не назначена'}\n"
                f"Chat ID: <code>{channel.chat_id}</code>")
        toggle = "⏸ Выключить публикацию" if channel.enabled else "▶️ Включить публикацию"
        rows: list[list[tuple[str, str]]] = [[("🏷 Изменить тематику", f"dcat:{channel.chat_id}"), (toggle, f"den:{channel.chat_id}")], [("🗑 Удалить бота из канала", f"dl:{channel.chat_id}")], [("⬅️ Назад", "nav:dst"), ("🏠 Главное меню", "nav:h")]]
        await self.render(chat_id, message_id, text, self.api.keyboard(rows))

    async def destination_categories(self, chat_id: int, message_id: int, destination_id: int) -> None:
        rows = [[(label, f"dset:{destination_id}:{category}")] for category, label in CATEGORY_LABELS.items()]
        rows.append([("⬅️ Назад", f"dc:{destination_id}")])
        await self.render(chat_id, message_id, "<b>Выберите тематику канала:</b>", self.api.keyboard(rows))

    async def notify_destination_added(self, channel_id: int) -> None:
        logger.info("Starting destination notification: channel_id={} admins={}", channel_id, len(self.admin_ids))
        channel = await self.service.destination(channel_id)
        if not channel:
            logger.warning("Destination notification skipped: channel_id={} is absent from database", channel_id)
            return
        text = f"📣 Бот добавлен в канал <b>{escape(channel.title or str(channel.chat_id))}</b>.\n\nВыберите тематику, чтобы разрешить публикации:"
        keys = self.api.keyboard([[(label, f"dset:{channel_id}:{category}")] for category, label in CATEGORY_LABELS.items()])
        async def notify(admin_id: int) -> None:
            try:
                await self.api.send(admin_id, text, keys)
                logger.info("Destination notification sent: channel_id={} admin_id={}", channel_id, admin_id)
            except Exception as error:
                logger.warning("Could not notify administrator {}: {}", admin_id, error)
        await asyncio.gather(*(notify(admin_id) for admin_id in self.admin_ids))
        logger.info("Finished destination notification: channel_id={}", channel_id)

    def run_in_background(self, coroutine: Awaitable[None], name: str) -> None:
        """Keep slow auxiliary work out of the update-polling loop."""
        task = asyncio.create_task(coroutine, name=name)
        self._background_tasks.add(task)
        def finish(completed: asyncio.Task[None]) -> None:
            self._background_tasks.discard(completed)
            if completed.cancelled():
                logger.info("Background task cancelled: {}", completed.get_name())
                return
            error = completed.exception()
            if error:
                logger.opt(exception=error).error("Background task failed: {}", completed.get_name())
        task.add_done_callback(finish)

    async def stats_view(self, chat_id: int, message_id: int, days: int = 1) -> None:
        data = await self.service.statistics(days)
        label = "Последние 24 часа" if days == 1 else f"Последние {days} дней"
        text = (f"📊 <b>{label}</b>\n\nПолучено сообщений: <b>{data['received']}</b>\nОбработано: <b>{data['processed']}</b>\n"
                f"AI relevant: <b>{data['relevant']}</b>\nОтклонено: <b>{data['rejected']}</b>\nДобавлено в очередь: <b>{data['queued']}</b>\n"
                f"Опубликовано: <b>{data['published']}</b>\nОшибок: <b>{data['errors']}</b>")
        rows = [[("Сегодня", "stat:1"), ("7 дней", "stat:7"), ("30 дней", "stat:30")], *self.nav()]
        await self.render(chat_id, message_id, text, self.api.keyboard(rows))

    async def system_view(self, chat_id: int, message_id: int) -> None:
        errors = await self.service.recent_errors(5)
        text = "🩺 <b>Система</b>\n\n🟢 Database\n🟢 Scheduler\n🟢 Telegram Bot\n🟢 AI interface"
        if errors:
            text += "\n\n⚠️ <b>Последние ошибки</b>"
            for error in errors:
                text += f"\n• {escape(error.component)} · {escape(error.error_type)}"
        else: text += "\n\nОшибок нет."
        await self.render(chat_id, message_id, text, self.api.keyboard(self.nav()))

    async def text_input(self, chat_id: int, user_id: int, text: str) -> None:
        async with self.service.sessions() as session: state = await get_state(session, user_id)
        if not state or not state.state: return
        if text == "/cancel":
            async with self.service.sessions() as session: await set_state(session, user_id, None)
            await self.api.send(chat_id, "Действие отменено."); return
        if state.state == AdminState.EDIT_POST:
            post_id = int(state.payload_json["post_id"])
            if not await self.service.stage_edit(user_id, post_id, text): await self.api.send(chat_id, "Текст слишком короткий или пост уже нельзя менять."); return
            async with self.service.sessions() as session: await set_state(session, user_id, AdminState.EDIT_PREVIEW, {"post_id": post_id, "text": text})
            await self.api.send(chat_id, f"<b>Предпросмотр</b>\n\n{escape(text[:3000])}", self.api.keyboard([[("✅ Сохранить", f"es:{post_id}"), ("❌ Отмена", "ec")]])); return
        if state.state == AdminState.SET_CUSTOM_TIME:
            try: value = datetime.strptime(text.strip(), "%d.%m.%Y %H:%M").replace(tzinfo=ZoneInfo(self.settings.timezone))
            except ValueError: await self.api.send(chat_id, "Введите дату в формате ДД.ММ.ГГГГ ЧЧ:ММ или /cancel."); return
            if value <= datetime.now(ZoneInfo(self.settings.timezone)): await self.api.send(chat_id, "Время должно быть в будущем."); return
            post_id = int(state.payload_json["post_id"]); await self.service.reschedule(user_id, post_id, value)
            async with self.service.sessions() as session: await set_state(session, user_id, None)
            await self.api.send(chat_id, f"✅ Перенесено на {date_text(value)}"); return
        if state.state == AdminState.ADD_SOURCE:
            source = await self.service.add_source(user_id, text)
            async with self.service.sessions() as session: await set_state(session, user_id, None)
            await self.api.send(chat_id, f"✅ Источник @{escape(source.username)} добавлен." if source else "Не удалось добавить источник. Проверьте username."); return
        if state.state == AdminState.ADD_SLOT:
            category = str(state.payload_json["category"]); ok = await self.service.add_slot(user_id, category, text.strip())
            async with self.service.sessions() as session: await set_state(session, user_id, None)
            await self.api.send(chat_id, "✅ Слот добавлен." if ok else "Не удалось добавить слот. Нужен уникальный формат HH:MM."); return
        prompt_kinds = {
            AdminState.EDIT_ANALYZE_PROMPT: "analyze",
            AdminState.EDIT_GENERATE_PROMPT: "generate",
        }
        if state.state in prompt_kinds:
            kind = prompt_kinds[state.state]
            ok = await self.service.set_prompt(user_id, kind, text)
            if not ok:
                await self.api.send(chat_id, "Промпт должен содержать от 100 до 3 500 символов. Попробуйте ещё раз или отправьте /cancel.")
                return
            async with self.service.sessions() as session: await set_state(session, user_id, None)
            label = "Стиль постов" if kind == "generate" else "Правила отбора"
            await self.api.send(chat_id, f"✅ {label} сохранены. Новые материалы будут обрабатываться с ними.")
            return

    async def handle_callback(self, callback: dict[str, Any]) -> None:
        user_id, message, data = callback.get("from", {}).get("id"), callback.get("message", {}), callback.get("data", "")
        chat_id, message_id = message.get("chat", {}).get("id"), message.get("message_id")
        await self.api.answer(callback["id"])
        if not self.allowed(user_id): return
        try:
            parts = data.split(":"); action = parts[0]
            if action == "nav":
                target = parts[1]
                if target == "h": await self.home(chat_id, message_id)
                elif target == "i": await self.inbox(chat_id, message_id, int(parts[2]))
                elif target in {"q", "p"}: await self.queue(chat_id, message_id, int(parts[2]), "queued" if target == "q" else "published")
                elif target == "src": await self.sources(chat_id, message_id)
                elif target == "dst": await self.destinations(chat_id, message_id)
                elif target == "chk": await self.check_news_menu(chat_id, message_id)
                elif target == "sch": await self.schedule(chat_id, message_id)
                elif target == "set": await self.settings_view(chat_id, message_id)
                elif target == "s": await self.stats_view(chat_id, message_id)
                elif target == "sys": await self.system_view(chat_id, message_id)
            elif action == "n": await self.show_news(chat_id, message_id, int(parts[1]))
            elif action == "p": await self.show_post(chat_id, message_id, int(parts[1]))
            elif action == "ap":
                post = await self.service.approve(user_id, int(parts[1])); await self.show_post(chat_id, message_id, post.id) if post else await self.home(chat_id, message_id)
            elif action == "rj": await self.confirm_reject(chat_id, message_id, int(parts[1]))
            elif action == "r":
                await self.service.reject(user_id, int(parts[1]), parts[2]); await self.inbox(chat_id, message_id, 1)
            elif action == "ed":
                async with self.service.sessions() as session: await set_state(session, user_id, AdminState.EDIT_POST, {"post_id": int(parts[1])})
                await self.api.send(chat_id, "Отправьте новый текст поста. Для отмены: /cancel")
            elif action == "es":
                async with self.service.sessions() as session: state = await get_state(session, user_id); await set_state(session, user_id, None)
                if state: await self.service.save_edit(user_id, int(parts[1]), str(state.payload_json["text"])); await self.show_post(chat_id, message_id, int(parts[1]))
            elif action == "ec":
                async with self.service.sessions() as session: await set_state(session, user_id, None)
                await self.home(chat_id, message_id)
            elif action == "pub": await self.confirm_publish(chat_id, message_id, int(parts[1]))
            elif action == "po":
                result, _ = await self.service.publish_now(user_id, int(parts[1])); text = "🧪 <b>DRY RUN</b>\nПубликация была бы выполнена сейчас." if result == "dry_run" else ("✅ Пост опубликован." if result == "published" else "❌ Публикация недоступна.")
                await self.render(chat_id, message_id, text, self.api.keyboard([[("⬅️ К посту", f"p:{parts[1]}")], *self.nav()]))
            elif action == "tm": await self.time_menu(chat_id, message_id, int(parts[1]))
            elif action == "ts":
                value = datetime.strptime(parts[2], "%Y%m%d%H%M").replace(tzinfo=ZoneInfo(self.settings.timezone)); await self.service.reschedule(user_id, int(parts[1]), value); await self.show_post(chat_id, message_id, int(parts[1]))
            elif action == "tc":
                async with self.service.sessions() as session: await set_state(session, user_id, AdminState.SET_CUSTOM_TIME, {"post_id": int(parts[1])})
                await self.api.send(chat_id, "Введите дату и время: ДД.ММ.ГГГГ ЧЧ:ММ\nДля отмены: /cancel")
            elif action == "cat": await self.category_menu(chat_id, message_id, int(parts[1]))
            elif action == "ct": await self.service.change_category(user_id, int(parts[1]), parts[2]); await self.show_post(chat_id, message_id, int(parts[1]))
            elif action == "del": await self.render(chat_id, message_id, "<b>Удалить пост из очереди?</b>", self.api.keyboard([[("🗑 Да, удалить", f"do:{parts[1]}"), ("↩️ Отмена", f"p:{parts[1]}")]]))
            elif action == "do": await self.service.delete_post(user_id, int(parts[1])); await self.queue(chat_id, message_id, 1)
            elif action == "full":
                post, _, _ = await self.service.post_card(int(parts[1])); await self.api.send(chat_id, escape(post.text) if post else "Не найден")
            elif action == "sc": await self.source_card(chat_id, message_id, parts[1])
            elif action == "st": await self.service.toggle_source(user_id, parts[1]); await self.source_card(chat_id, message_id, parts[1])
            elif action == "sp": await self.service.change_source_priority(user_id, parts[1], int(parts[2])); await self.source_card(chat_id, message_id, parts[1])
            elif action == "sa":
                async with self.service.sessions() as session: await set_state(session, user_id, AdminState.ADD_SOURCE)
                await self.api.send(chat_id, "Отправьте Telegram URL или @username. Для отмены: /cancel")
            elif action == "sh": await self.schedule_category(chat_id, message_id, parts[1])
            elif action == "sadd":
                async with self.service.sessions() as session: await set_state(session, user_id, AdminState.ADD_SLOT, {"category": parts[1]})
                await self.api.send(chat_id, "Введите время в формате HH:MM. Для отмены: /cancel")
            elif action == "sd": await self.service.delete_slot(user_id, int(parts[1])); await self.schedule(chat_id, message_id)
            elif action == "lim": await self.service.update_daily_limit(user_id, parts[1], int(parts[2])); await self.schedule_category(chat_id, message_id, parts[1])
            elif action == "dr":
                dry = await self.service.runtime_dry_run()
                if dry: await self.render(chat_id, message_id, "⚠️ После этого бот сможет реально публиковать сообщения.\n\nВключить реальные публикации?", self.api.keyboard([[("✅ Да", "dro"), ("❌ Отмена", "nav:set")]]))
                else: await self.service.set_runtime_dry_run(user_id, True); await self.settings_view(chat_id, message_id)
            elif action == "dro": await self.service.set_runtime_dry_run(user_id, False); await self.settings_view(chat_id, message_id)
            elif action == "stat": await self.stats_view(chat_id, message_id, int(parts[1]))
            elif action == "aa":
                current = await self.service.auto_approval()
                await self.service.set_auto_approval(user_id, not current)
                await self.settings_view(chat_id, message_id)
            elif action == "mdl": await self.model_menu(chat_id, message_id)
            elif action == "pr": await self.prompt_view(chat_id, message_id, parts[1])
            elif action == "pe":
                states = {"analyze": AdminState.EDIT_ANALYZE_PROMPT, "generate": AdminState.EDIT_GENERATE_PROMPT}
                if parts[1] not in states: return
                async with self.service.sessions() as session: await set_state(session, user_id, states[parts[1]])
                await self.api.send(chat_id, "Отправьте полный текст промпта одним сообщением (100–3 500 символов). Новая версия применится к следующим материалам. Для отмены: /cancel")
            elif action == "pd":
                if await self.service.reset_prompt(user_id, parts[1]):
                    await self.prompt_view(chat_id, message_id, parts[1])
            elif action == "ms":
                if await self.service.set_active_model(user_id, parts[1]):
                    if self.on_model_change: await self.on_model_change(parts[1])
                    await self.render(chat_id, message_id, f"✅ Модель изменена: <code>{escape(parts[1])}</code>", self.api.keyboard([[("⚙️ Настройки", "nav:set")], *self.nav()]))
            elif action == "ck":
                if not self.check_news:
                    await self.render(chat_id, message_id, "❌ Ручная синхронизация недоступна.", self.api.keyboard(self.nav()))
                elif self._check_task and not self._check_task.done():
                    await self.render(chat_id, message_id, "⏳ <b>Проверка уже выполняется</b>\n\nПрогресс появится здесь после следующего обновления.", self.api.keyboard(self.nav()))
                else:
                    await self.render(chat_id, message_id, "⏳ <b>Проверка запущена в фоне</b>\n\nМожно продолжать пользоваться панелью. Здесь будет показан прогресс.", self.api.keyboard(self.nav()))
                    self._check_task = asyncio.create_task(self.run_check_job(chat_id, message_id, int(parts[1])))
            elif action == "dc": await self.destination_card(chat_id, message_id, int(parts[1]))
            elif action == "dcat": await self.destination_categories(chat_id, message_id, int(parts[1]))
            elif action == "dset":
                await self.service.set_destination_category(user_id, int(parts[1]), parts[2]); await self.destination_card(chat_id, message_id, int(parts[1]))
            elif action == "den":
                channel = await self.service.destination(int(parts[1]))
                if channel: await self.service.set_destination_enabled(user_id, channel.chat_id, not channel.enabled)
                await self.destination_card(chat_id, message_id, int(parts[1]))
            elif action == "dl":
                await self.render(chat_id, message_id, "⚠️ <b>Удалить бота из канала?</b>\n\nБот перестанет публиковать новости и выйдет из этого канала.", self.api.keyboard([[("🗑 Да, удалить", f"dlo:{parts[1]}"), ("↩️ Отмена", f"dc:{parts[1]}")]]))
            elif action == "dlo":
                await self.api.call("leaveChat", {"chat_id": int(parts[1])})
                await self.service.remove_destination(user_id, int(parts[1]))
                await self.destinations(chat_id, message_id)
        except Exception:
            logger.exception("Admin callback failed")
            await self.api.answer(callback["id"], "Действие не выполнено", True)

    async def handle(self, update: dict[str, Any]) -> None:
        if callback := update.get("callback_query"): await self.handle_callback(callback); return
        if membership := update.get("my_chat_member"):
            chat, new = membership.get("chat", {}), membership.get("new_chat_member", {})
            status = new.get("status", "")
            logger.info("Received bot membership update: chat_id={} type={} status={}", chat.get("id"), chat.get("type"), status)
            if chat.get("type") in {"channel", "supergroup"} and status in {"member", "administrator"}:
                try:
                    channel = await self.service.register_destination(int(chat["id"]), str(chat.get("title", "")), chat.get("username"))
                except Exception:
                    logger.exception("Could not save destination after membership update: chat_id={} title={}", chat.get("id"), str(chat.get("title", ""))[:120])
                    raise
                logger.info("Destination saved: channel_id={} title={}", channel.chat_id, channel.title)
                # The destination is saved before notifying operators. A slow
                # Telegram send must never stop the panel from receiving updates.
                self.run_in_background(self.notify_destination_added(channel.chat_id), f"destination-notify-{channel.chat_id}")
            elif chat.get("type") in {"channel", "supergroup"} and status in {"left", "kicked"}:
                try:
                    await self.service.remove_destination(0, int(chat["id"]))
                    logger.info("Destination disabled after bot removal: channel_id={}", chat.get("id"))
                except Exception:
                    logger.exception("Could not disable destination after bot removal: channel_id={}", chat.get("id"))
                    raise
            return
        message = update.get("message")
        if not message: return
        user_id, chat_id, text = message.get("from", {}).get("id"), message.get("chat", {}).get("id"), message.get("text", "")
        if not self.allowed(user_id): return
        command = text.split()[0].split("@", 1)[0] if text else ""
        if command in {"/start", "/panel"}: await self.home(chat_id); return
        await self.text_input(chat_id, user_id, text)

    async def run(self) -> None:
        logger.info("Telegram control panel started for {} administrators", len(self.admin_ids))
        while True:
            try:
                updates = await self.api.updates(self.offset, ["message", "callback_query", "my_chat_member"])
                for update in updates:
                    self.offset = max(self.offset, int(update["update_id"]) + 1); await self.handle(update)
            except asyncio.CancelledError: raise
            except Exception: logger.exception("Admin control panel polling failed"); await asyncio.sleep(3)


def date_text(value: datetime | None) -> str:
    return value.strftime("%d.%m %H:%M") if value else "не назначено"
