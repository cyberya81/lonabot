"""
Парсинг обновлений и онлайна LonaRPG
"""
import re
import json
import html
import asyncio
import logging
from datetime import datetime
from typing import Optional, Dict, Any, List

import aiohttp

from aiogram import Bot, Router, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.enums import ParseMode, ChatType

from config import (
    DEFAULT_ADMINS, UPDATES_FILE, UPDATES_CHECK_INTERVAL,
    UPDATES_CHAT_ID, UPDATES_THREAD_ID, UPDATES_URL,
    VERSION_JSON_URL, ONLINE_API_URL, LAUNCHER_URL, MAPS_FILE,
    NEWS_JSON_URL, ONLINE_CACHE_TTL, MAPS_CACHE_TTL,
    SERVER_STATUS_URLS, SERVER_DISPLAY_NAMES, STATUS_REQUEST_TIMEOUT
)
from utils import (
    load_json_async, save_json_async,
    is_user_admin, pluralize, reply_in_topic
)

logger = logging.getLogger(__name__)

parse_router = Router()
parse_router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))


MAX_MESSAGE_LENGTH = 4000


class BaseCache:
    """Базовый кэш с TTL."""

    def __init__(self, ttl: int):
        self._timestamp: float = 0.0
        self._ttl = ttl

    def is_fresh(self) -> bool:
        return (
            self._has_data()
            and (datetime.now().timestamp() - self._timestamp) < self._ttl
        )

    def _has_data(self) -> bool:
        raise NotImplementedError

    def _touch(self):
        self._timestamp = datetime.now().timestamp()

    def age_seconds(self) -> int:
        return int(datetime.now().timestamp() - self._timestamp)


class OnlineCache(BaseCache):
    """Кэш данных онлайна с TTL."""

    def __init__(self):
        super().__init__(ttl=ONLINE_CACHE_TTL)
        self._data: Optional[Dict[str, Any]] = None

    def _has_data(self) -> bool:
        return self._data is not None

    def get(self) -> Optional[Dict[str, Any]]:
        return self._data

    def set(self, data: Dict[str, Any]):
        self._data = data
        self._touch()


class MapsCache(BaseCache):
    """Кэш карт локаций с TTL."""

    def __init__(self):
        super().__init__(ttl=MAPS_CACHE_TTL)
        self._data: Dict[str, str] = {}

    def _has_data(self) -> bool:
        return bool(self._data)

    def get_location(self, map_id: int) -> str:
        return self._data.get(str(map_id), f"Локация #{map_id}")

    def set(self, data: Dict[str, str]):
        self._data = data
        self._touch()


class ServerStatusCache(BaseCache):
    """Кэш статуса одного игрового сервера с TTL."""

    def __init__(self):
        super().__init__(ttl=ONLINE_CACHE_TTL)
        self._data: Optional[Dict[str, Any]] = None

    def _has_data(self) -> bool:
        return self._data is not None

    def get(self) -> Optional[Dict[str, Any]]:
        return self._data

    def set(self, data: Dict[str, Any]):
        self._data = data
        self._touch()


_online_cache = OnlineCache()
_maps_cache = MapsCache()
# Свой кэш на каждый сервер — падение одного не сбрасывает данные другого
_status_caches: Dict[str, ServerStatusCache] = {
    key: ServerStatusCache() for key in SERVER_STATUS_URLS
}


async def load_maps_cache():
    """Загружает карты локаций в кэш, если кэш устарел или пуст."""
    if _maps_cache.is_fresh():
        return
    try:
        data = await load_json_async(MAPS_FILE)
        _maps_cache.set(data)
        logger.debug("Карты локаций загружены в кэш")
    except Exception as e:
        logger.error("Ошибка загрузки карт: %s", e)


def get_map_name(map_id: int) -> str:
    """Возвращает название локации по map_id из кэша."""
    if map_id > 10000:
        return "Личный дом"
    return _maps_cache.get_location(map_id)


async def get_updates_settings() -> Dict[str, Any]:
    return await load_json_async(UPDATES_FILE)


async def set_updates_enabled(enabled: bool):
    data = await load_json_async(UPDATES_FILE)
    data["enabled"] = enabled
    await save_json_async(UPDATES_FILE, data)


async def save_last_version(version: str):
    data = await load_json_async(UPDATES_FILE)
    data["last_version"] = version
    data["last_check"] = datetime.now().isoformat()
    await save_json_async(UPDATES_FILE, data)


def format_last_check(last_check_str: Optional[str]) -> str:
    if not last_check_str or last_check_str == "никогда":
        return "никогда"
    try:
        dt = datetime.fromisoformat(last_check_str.replace("Z", "+00:00"))
        now = datetime.now()
        delta_seconds = int((now - dt).total_seconds())
        if delta_seconds < 60:
            return f"{delta_seconds} секунд назад"
        elif delta_seconds < 3600:
            minutes = delta_seconds // 60
            return f"{minutes} {pluralize(minutes, 'минуту', 'минуты', 'минут')} назад"
        elif delta_seconds < 86400:
            hours = delta_seconds // 3600
            return f"{hours} {pluralize(hours, 'час', 'часа', 'часов')} назад"
        else:
            days = delta_seconds // 86400
            return f"{days} {pluralize(days, 'день', 'дня', 'дней')} назад"
    except Exception:
        return last_check_str


async def fetch_online_data(session: aiohttp.ClientSession) -> Optional[Dict[str, Any]]:
    """Получает данные онлайна. Использует кэш при наличии свежих данных."""
    if _online_cache.is_fresh():
        return _online_cache.get()
    try:
        async with session.get(ONLINE_API_URL) as response:
            if response.status == 200:
                data = await response.json()
                _online_cache.set(data)
                return data
    except Exception as e:
        logger.error("Ошибка получения онлайна: %s", e)
    return _online_cache.get()


async def fetch_server_status(session: aiohttp.ClientSession, key: str) -> Optional[Dict[str, Any]]:
    """
    Получает статус одного игрового сервера. Использует кэш при наличии
    свежих данных. Таймаут короткий и независимый от общего клиента —
    чтобы зависший сервер не задерживал ответ по остальным.
    """
    cache = _status_caches[key]
    if cache.is_fresh():
        return cache.get()
    try:
        timeout = aiohttp.ClientTimeout(total=STATUS_REQUEST_TIMEOUT)
        async with session.get(SERVER_STATUS_URLS[key], timeout=timeout) as response:
            if response.status == 200:
                data = await response.json()
                cache.set(data)
                return data
    except Exception as e:
        logger.error("Ошибка получения статуса сервера '%s': %s", key, e)
    return cache.get()


async def fetch_all_server_statuses(session: aiohttp.ClientSession) -> Dict[str, Optional[Dict[str, Any]]]:
    """Параллельно опрашивает все игровые сервера."""
    keys = list(SERVER_STATUS_URLS.keys())
    results = await asyncio.gather(
        *(fetch_server_status(session, key) for key in keys)
    )
    return dict(zip(keys, results))


class UpdateChecker:
    def __init__(self, bot: Bot):
        self.bot = bot
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self):
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10, connect=5)
        )
        self._running = True
        self._task = asyncio.create_task(self._check_updates_loop())

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def _check_updates_loop(self):
        while self._running:
            try:
                settings = await get_updates_settings()
                if settings.get("enabled", False):
                    await self._check_for_updates()
            except Exception as e:
                logger.error("Ошибка при проверке обновлений: %s", e)
            await asyncio.sleep(UPDATES_CHECK_INTERVAL)

    async def _fetch_version_info(self) -> Optional[Dict[str, Any]]:
        try:
            async with self._session.get(VERSION_JSON_URL) as response:
                if response.status == 200:
                    return await response.json()
        except Exception as e:
            logger.error("Ошибка получения version.json: %s", e)
        return None

    async def _fetch_patch_content(self) -> str:
        try:
            headers = {
                "User-Agent": "LonaRPG-Bot/1.0",
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0"
            }
            timeout = aiohttp.ClientTimeout(total=30, connect=5)
            async with self._session.get(NEWS_JSON_URL, headers=headers, timeout=timeout) as response:
                if response.status != 200:
                    logger.error("HTTP %d при получении news.json", response.status)
                    return ""
                raw_text = await self._read_news_text(response)
            return self._format_news_text(raw_text)
        except Exception as e:
            logger.error("Ошибка получения описания патча: %s", e)
        return ""

    @staticmethod
    async def _read_news_text(response: aiohttp.ClientResponse) -> str:
        """
        Достаёт текст новости из ответа news.json.
        Эндпоинт может отдавать как обычный текст, так и JSON
        (строку, {"text": "..."} и т.п.) — поддерживаем оба варианта.
        """
        raw = await response.text()
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return raw

        if isinstance(data, str):
            return data

        if isinstance(data, list) and data:
            data = data[0]

        if isinstance(data, dict):
            for key in ("text", "news", "content", "patch", "message", "body"):
                value = data.get(key)
                if isinstance(value, str):
                    return value
            for value in data.values():
                if isinstance(value, str):
                    return value

        return raw

    # На сайте заголовок блока (эмодзи + короткая фраза) в JSON слеплен
    # с описанием без пробела/переноса, например:
    # "...на серверСистема сохранения..." — граница видна по переходу
    # "строчная кириллица" -> "ПРописная кириллица".
    _GLUE_BOUNDARY_RE = re.compile(r"(?<=[а-яё])(?=[А-ЯЁ])")

    def _format_news_text(self, raw_text: str) -> str:
        """
        Форматирует текст новости для Telegram, сохраняя абзацы как есть.
        Первый блок (заголовок патча) выделяется жирным целиком.
        В остальных блоках заголовок бывает слеплен с описанием без
        разделителя — такие места разделяются переносом строки,
        а заголовок блока выделяется жирным.
        """
        if not raw_text:
            return ""

        text = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            return ""

        blocks = [b.strip("\n") for b in re.split(r"\n{2,}", text) if b.strip()]
        if not blocks:
            return ""

        formatted = [f"<b>{html.escape(blocks[0].strip(), quote=False)}</b>"]
        formatted.extend(self._format_block(block) for block in blocks[1:])

        result = "\n\n".join(formatted)
        logger.info("Получен текст патча, длина: %d символов", len(result))
        return result

    def _format_block(self, block: str) -> str:
        """Разделяет слепленные заголовок и описание внутри блока новости."""
        match = self._GLUE_BOUNDARY_RE.search(block)
        if not match:
            return html.escape(block, quote=False)

        title = html.escape(block[:match.start()].strip(), quote=False)
        rest = html.escape(block[match.start():].strip(), quote=False)
        return f"<b>{title}</b>\n{rest}"

    async def _check_for_updates(self):
        version_info = await self._fetch_version_info()
        if not version_info:
            logger.warning("Не удалось получить version.json")
            return

        current_version = version_info.get("version")
        download_url = version_info.get("download_url", "")

        if not current_version:
            logger.warning("Не удалось определить версию")
            return

        settings = await get_updates_settings()
        last_version = settings.get("last_version")

        logger.info("Проверка обновлений: текущая=%s, последняя=%s", current_version, last_version)

        if last_version is not None and current_version != last_version:
            patch_content = await self._fetch_patch_content()
            await self._send_update_notification(current_version, download_url, patch_content)

        await save_last_version(current_version)

    def _build_notification_text(self, version: str, content: str, footer: str) -> str:
        """Собирает текст уведомления, обрезая content если не влезает."""
        if not content:
            # Фолбэк на случай, если не удалось получить текст новости —
            # чтобы уведомление не превратилось в пустое сообщение с одной ссылкой.
            fallback_header = (
                f"🎮 <b>Вышло обновление LonaRPG Online!</b>\n"
                f"📦 <b>Версия:</b> {version}\n"
            )
            return fallback_header + footer

        full = content + footer
        if len(full) <= MAX_MESSAGE_LENGTH:
            return full

        available = MAX_MESSAGE_LENGTH - len(footer) - len("\n<i>…</i>")
        if available <= 0:
            return content[:MAX_MESSAGE_LENGTH]

        truncated = content[:available]
        last_newline = truncated.rfind("\n")
        if last_newline > 0:
            truncated = truncated[:last_newline]

        return truncated + "\n<i>…</i>" + footer

    async def _send_update_notification(self, version: str, download_url: str, content: str = ""):
        footer = f"\n\n🔗 <a href='{UPDATES_URL}'>Подробнее на сайте</a>"
        text = self._build_notification_text(version, content, footer)

        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📥 Скачать",
                    url=download_url if download_url else UPDATES_URL
                ),
                InlineKeyboardButton(text="🚀 Лаунчер", url=LAUNCHER_URL)
            ]
        ])

        try:
            await self.bot.send_message(
                chat_id=UPDATES_CHAT_ID,
                message_thread_id=UPDATES_THREAD_ID,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
                disable_web_page_preview=True
            )
            logger.info("Уведомление об обновлении отправлено: %s", version)
        except Exception as e:
            logger.error("Ошибка отправки уведомления: %s", e)

    async def force_check(self) -> str:
        try:
            settings = await get_updates_settings()
            old_version = settings.get("last_version", "не определена")
            await self._check_for_updates()
            settings = await get_updates_settings()
            new_version = settings.get("last_version", "не определена")
            return f"✅ Проверка завершена\nБыла: {old_version}\nСейчас: {new_version}"
        except Exception as e:
            return f"❌ Ошибка: {e}"


@parse_router.message(F.text.regexp(r"^\+обновы$", flags=re.IGNORECASE))
async def enable_updates_handler(message: Message, bot: Bot):
    if not await is_user_admin(bot, message.chat.id, message.from_user.id):
        return
    await set_updates_enabled(True)
    await reply_in_topic(message, "✅ Уведомления об обновлениях игры включены.")


@parse_router.message(F.text.regexp(r"^-обновы$", flags=re.IGNORECASE))
async def disable_updates_handler(message: Message, bot: Bot):
    if not await is_user_admin(bot, message.chat.id, message.from_user.id):
        return
    await set_updates_enabled(False)
    await reply_in_topic(message, "❌ Уведомления об обновлениях игры выключены.")


@parse_router.message(F.text.regexp(r"^обновы\??$", flags=re.IGNORECASE))
async def updates_status_handler(message: Message, bot: Bot):
    settings = await get_updates_settings()
    enabled = settings.get("enabled", False)
    last_check_raw = settings.get("last_check", "никогда")
    last_version = settings.get("last_version", "—")
    last_check = format_last_check(last_check_raw)
    status = "включены ✅" if enabled else "выключены ❌"
    text = (
        f"📊 <b>Статус:</b> {status}\n"
        f"📅 <b>Проверка:</b> {last_check}\n"
        f"🏷️ <b>Текущая версия:</b> {last_version}"
    )
    await reply_in_topic(message, text)


@parse_router.message(F.text.regexp(r"^!проверить$", flags=re.IGNORECASE))
async def force_check_handler(message: Message, update_checker: UpdateChecker):
    if message.from_user.id not in DEFAULT_ADMINS:
        return
    await reply_in_topic(message, "🔄 Проверяю обновления...")
    result = await update_checker.force_check()
    await reply_in_topic(message, result)


@parse_router.message(F.text.regexp(r"^(?:[!/]?)статус$", flags=re.IGNORECASE))
async def status_handler(message: Message, http_session: aiohttp.ClientSession):
    statuses = await fetch_all_server_statuses(http_session)

    server_keys = list(SERVER_STATUS_URLS.keys())
    if not any(data and data.get("ok") for data in statuses.values()):
        text = "🩸 <b>LonaRPG Online</b>\n\n<b>Сервера недоступны</b>"
        await reply_in_topic(message, text)
        return

    name_width = max(len(SERVER_DISPLAY_NAMES[key]) for key in server_keys) + 2
    lines = []
    for key in server_keys:
        data = statuses.get(key)
        name = SERVER_DISPLAY_NAMES[key]
        if data and data.get("ok"):
            icon = "🟢"
            online = data.get("online", 0)
        else:
            icon = "🔴"
            online = 0
        lines.append(f"{icon} ▸ {name.ljust(name_width)}{online}")

    text = "🩸 <b>LonaRPG Online</b>\n\n<pre>" + "\n".join(lines) + "</pre>"
    await reply_in_topic(message, text)


@parse_router.message(F.text.regexp(r"^(?:[!/]?)онлайн\??$", flags=re.IGNORECASE))
async def online_handler(message: Message, http_session: aiohttp.ClientSession):
    await load_maps_cache()
    data = await fetch_online_data(http_session)

    if not data or not data.get("ok"):
        await reply_in_topic(message, "❌ Не удалось получить данные")
        return

    players: List[Dict[str, Any]] = data.get("players", [])

    if not players:
        text = "<b>🩸LonaRPG Online</b>\n\n<b>Онлайн:</b> 0\n\n<i>Нет игроков</i>"
        await reply_in_topic(message, text)
        return

    online_total = len(players)
    lines = [
        "<b>🩸LonaRPG Online</b>",
        f"<b>Онлайн:</b> {online_total}",
        ""
    ]

    for player in players:
        nick = player.get("nick", "???")
        map_id = player.get("map_id")
        location = get_map_name(map_id) if map_id is not None else " "
        lines.append(f"• {nick}")
        lines.append(f"<code>{location}</code>")

    await reply_in_topic(message, "\n".join(lines))