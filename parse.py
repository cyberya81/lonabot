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
    VERSION_JSON_URL, ONLINE_API_URL, LAUNCHER_URL, MAPS_FILE
)
from utils import (
    load_json_async, save_json_async,
    is_user_admin, pluralize, reply_in_topic
)

logger = logging.getLogger(__name__)

parse_router = Router()
parse_router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))


# ============== Константы ==============

MAX_MESSAGE_LENGTH = 4000  # Немного меньше лимита Telegram (4096), запас на форматирование
MAX_LIST_ITEMS = 3          # Максимум пунктов ul при парсинге патча
ONLINE_CACHE_TTL = 15       # Секунды
MAPS_CACHE_TTL = 3600       # 1 час


# ============== Кэш онлайна (инкапсулирован в класс) ==============

class OnlineCache:
    """Кэш данных онлайна с TTL."""

    def __init__(self, ttl: int = ONLINE_CACHE_TTL):
        self._data: Optional[Dict[str, Any]] = None
        self._timestamp: float = 0.0
        self._ttl = ttl

    def is_fresh(self) -> bool:
        return (
            self._data is not None
            and (datetime.now().timestamp() - self._timestamp) < self._ttl
        )

    def get(self) -> Optional[Dict[str, Any]]:
        return self._data

    def set(self, data: Dict[str, Any]):
        self._data = data
        self._timestamp = datetime.now().timestamp()

    def age_seconds(self) -> int:
        return int(datetime.now().timestamp() - self._timestamp)


_online_cache = OnlineCache()


# ============== Кэш карт локаций (инкапсулирован в класс) ==============

class MapsCache:
    """Кэш карт локаций с TTL."""

    def __init__(self, ttl: int = MAPS_CACHE_TTL):
        self._data: Dict[str, str] = {}
        self._timestamp: float = 0.0
        self._ttl = ttl

    def is_fresh(self) -> bool:
        return (
            bool(self._data)
            and (datetime.now().timestamp() - self._timestamp) < self._ttl
        )

    def get_location(self, map_id: int) -> str:
        return self._data.get(str(map_id), f"Локация #{map_id}")

    def set(self, data: Dict[str, str]):
        self._data = data
        self._timestamp = datetime.now().timestamp()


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
    """
    Возвращает название локации по map_id из кэша.
    Кэш должен быть предварительно загружен через load_maps_cache().
    """
    return _maps_cache.get_location(map_id)


# ============== Работа с настройками обновлений ==============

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


# ============== Получение онлайна с кэшированием ==============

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

    # Возвращаем устаревший кэш как запасной вариант
    return _online_cache.get()


# ============== Планировщик проверки обновлений ==============

class UpdateChecker:
    def __init__(self, bot: Bot):
        self.bot = bot
        self._running = False
        self._task: Optional[asyncio.Task] = None
        # Одна сессия на весь жизненный цикл объекта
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
            # Для патча используем увеличенный таймаут через отдельный запрос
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

    def _extract_patch_content(self, tree) -> str:
        content_parts = []

        # Ищем заголовок патча, исключаем слайдер
        patch_headers = tree.xpath("""
            //h2[
                contains(text(), '✨') 
                and contains(text(), 'Патч LonaRPG')
                and not(ancestor::div[contains(@class, 'updates-slider')])
                and not(ancestor::article[contains(@class, 'update-slide')])
            ]
        """)

        # Запасной вариант без эмодзи
        if not patch_headers:
            patch_headers = tree.xpath("""
                //h2[
                    contains(text(), 'Патч LonaRPG')
                    and not(ancestor::div[contains(@class, 'updates-slider')])
                    and not(ancestor::article[contains(@class, 'update-slide')])
                ]
            """)

        if not patch_headers:
            logger.warning("Не найден заголовок актуального патча на странице")
            return ""

        patch_h2 = patch_headers[0]
        header_text = self._clean_text(patch_h2.text_content())
        content_parts.append(f"<b>{header_text}</b>")

        logger.info("Найден патч: %s", header_text)

        # Ищем дату патча (следующий h3 после заголовка)
        date_h3 = patch_h2.getnext()
        if date_h3 is not None and date_h3.tag == "h3" and "📅" in date_h3.text_content():
            date_text = self._clean_text(date_h3.text_content())
            content_parts.append(f"\n{date_text}")
            current = date_h3.getnext()
        else:
            current = patch_h2.getnext()

        # Парсим контент до разделителя
        while current is not None:
            # Останавливаемся на разделителе или блоке "прошлые версии"
            if current.tag == "hr":
                break
            if current.tag == "h2" and (
                    "🧾" in current.text_content()
                    or "прошлых версиях" in current.text_content().lower()
            ):
                break

            if current.tag == "h3":
                text = self._clean_text(current.text_content())
                if text and "📅" not in text:  # Пропускаем дубли даты
                    content_parts.append(f"\n\n<b>{text}</b>")

            elif current.tag == "p":
                text = self._clean_text(current.text_content())
                if text:
                    content_parts.append(f"\n{text}")

            elif current.tag == "ul":
                items = current.xpath(".//li")
                for item in items[:MAX_LIST_ITEMS]:
                    item_text = self._clean_text(item.text_content())
                    if item_text:
                        content_parts.append(f"\n• {item_text}")
                if len(items) > MAX_LIST_ITEMS:
                    content_parts.append(f"\n<i>...и ещё {len(items) - MAX_LIST_ITEMS}</i>")

            elif current.tag == "div" and "warning-box" in current.get("class", ""):
                text = self._clean_text(current.text_content())
                if "🔥 Итог" in text:
                    content_parts.append(f"\n\n{text}")
                    break  # Итог обычно последний блок

            current = current.getnext()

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

    async def _send_update_notification(self, version: str, download_url: str, content: str = ""):
        header = f"🎮 <b>Вышло обновление LonaRPG Online!</b>\n"
        header += f"📦 <b>Версия:</b> {version}\n"
        footer = f"\n\n🔗 <a href='{UPDATES_URL}'>Подробнее на сайте</a>"

        full_message = header + "\n" + content + footer if content else header + footer

        if len(full_message) > MAX_MESSAGE_LENGTH:
            full_message = header + footer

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
                text=full_message,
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


# ============== Хэндлеры управления обновлениями ==============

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
    """
    update_checker передаётся через workflow_data диспетчера,
    зарегистрированный в main.py через dp["update_checker"].
    """
    if message.from_user.id not in DEFAULT_ADMINS:
        return

    await reply_in_topic(message, "🔄 Проверяю обновления...")
    result = await update_checker.force_check()
    await reply_in_topic(message, result)


# ============== Хэндлер онлайна ==============

@parse_router.message(F.text.regexp(r"^(?:[!/]?)онлайн\??$", flags=re.IGNORECASE))
async def online_handler(message: Message, http_session: aiohttp.ClientSession):
    """
    http_session передаётся через workflow_data диспетчера,
    зарегистрированный в main.py через dp["http_session"].
    """
    # Загружаем карты в кэш перед обработкой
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