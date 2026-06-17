"""
Парсинг обновлений и онлайна LonaRPG
"""
import re
import asyncio
import logging
from datetime import datetime
from typing import Optional, Dict, Any, List

import aiohttp
from lxml import html as lxml_html

from aiogram import Bot, Router, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.enums import ParseMode, ChatType

from config import (
    DEFAULT_ADMINS, UPDATES_FILE, UPDATES_CHECK_INTERVAL,
    UPDATES_CHAT_ID, UPDATES_THREAD_ID, UPDATES_URL,
    VERSION_JSON_URL, ONLINE_API_URL, LAUNCHER_URL, MAPS_FILE,
    ONLINE_CACHE_TTL, MAPS_CACHE_TTL, MAX_LIST_ITEMS
)
from utils import (
    load_json_async, save_json_async,
    is_user_admin, pluralize, reply_in_topic
)

logger = logging.getLogger(__name__)

parse_router = Router()
parse_router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))


MAX_MESSAGE_LENGTH = 4000

XPATH_PATCH_HEADER_EMOJI = """
    //h2[
        contains(text(), '✨')
        and contains(text(), 'Патч LonaRPG')
        and not(ancestor::div[contains(@class, 'updates-slider')])
        and not(ancestor::article[contains(@class, 'update-slide')])
    ]
"""

XPATH_PATCH_HEADER_FALLBACK = """
    //h2[
        contains(text(), 'Патч LonaRPG')
        and not(ancestor::div[contains(@class, 'updates-slider')])
        and not(ancestor::article[contains(@class, 'update-slide')])
    ]
"""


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


_online_cache = OnlineCache()
_maps_cache = MapsCache()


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
            async with self._session.get(UPDATES_URL, headers=headers, timeout=timeout) as response:
                if response.status != 200:
                    logger.error("HTTP %d при получении страницы обновлений", response.status)
                    return ""
                page_content = await response.text()
            tree = lxml_html.fromstring(page_content)
            return self._extract_patch_content(tree)
        except Exception as e:
            logger.error("Ошибка получения описания патча: %s", e)
        return ""

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        text = re.sub(r"\s+", " ", text)
        return text.strip()

    def _find_patch_header(self, tree):
        """Ищет заголовок актуального патча на странице."""
        headers = tree.xpath(XPATH_PATCH_HEADER_EMOJI)
        if not headers:
            headers = tree.xpath(XPATH_PATCH_HEADER_FALLBACK)
        return headers[0] if headers else None

    def _parse_date_element(self, patch_h2):
        """Возвращает (date_text_or_None, next_element)."""
        date_h3 = patch_h2.getnext()
        if date_h3 is not None and date_h3.tag == "h3" and "📅" in date_h3.text_content():
            return self._clean_text(date_h3.text_content()), date_h3.getnext()
        return None, patch_h2.getnext()

    def _parse_body(self, start_element) -> List[str]:
        """Парсит тело патча от start_element до разделителя."""
        parts = []
        current = start_element

        while current is not None:
            if current.tag == "hr":
                break
            if current.tag == "h2" and (
                "🧾" in current.text_content()
                or "прошлых версиях" in current.text_content().lower()
            ):
                break

            if current.tag == "h3":
                text = self._clean_text(current.text_content())
                if text and "📅" not in text:
                    parts.append(f"\n\n<b>{text}</b>")

            elif current.tag == "p":
                text = self._clean_text(current.text_content())
                if text:
                    parts.append(f"\n{text}")

            elif current.tag == "ul":
                items = current.xpath(".//li")
                for item in items[:MAX_LIST_ITEMS]:
                    item_text = self._clean_text(item.text_content())
                    if item_text:
                        parts.append(f"\n• {item_text}")
                if len(items) > MAX_LIST_ITEMS:
                    parts.append(f"\n<i>...и ещё {len(items) - MAX_LIST_ITEMS}</i>")

            elif current.tag == "div" and "warning-box" in current.get("class", ""):
                text = self._clean_text(current.text_content())
                if "🔥 Итог" in text:
                    parts.append(f"\n\n{text}")
                    break

            current = current.getnext()

        return parts

    def _extract_patch_content(self, tree) -> str:
        patch_h2 = self._find_patch_header(tree)
        if not patch_h2:
            logger.warning("Не найден заголовок актуального патча на странице")
            return ""

        header_text = self._clean_text(patch_h2.text_content())
        logger.info("Найден патч: %s", header_text)

        content_parts = [f"<b>{header_text}</b>"]

        date_text, next_element = self._parse_date_element(patch_h2)
        if date_text:
            content_parts.append(f"\n{date_text}")

        content_parts.extend(self._parse_body(next_element))

        result = "\n".join(content_parts)

        if result:
            logger.info("Спарсен патч, длина: %d символов", len(result))
        else:
            logger.warning("Контент патча пуст после парсинга")

        return result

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
        header = f"🎮 <b>Вышло обновление LonaRPG Online!</b>\n📦 <b>Версия:</b> {version}\n"

        if not content:
            return header + footer

        full = header + "\n" + content + footer
        if len(full) <= MAX_MESSAGE_LENGTH:
            return full

        available = MAX_MESSAGE_LENGTH - len(header) - len(footer) - len("\n") - len("\n<i>…</i>")
        if available <= 0:
            return header + footer

        truncated = content[:available]
        last_newline = truncated.rfind("\n")
        if last_newline > 0:
            truncated = truncated[:last_newline]

        return header + "\n" + truncated + "\n<i>…</i>" + footer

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