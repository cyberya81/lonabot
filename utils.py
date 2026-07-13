"""
Вспомогательные функции для бота
"""
import json
import re
import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple, Dict, Any
from urllib.parse import urlparse

import aiofiles
from aiogram import Bot
from aiogram.types import Message, ChatMemberAdministrator, ChatMemberOwner, ChatPermissions
from aiogram.exceptions import TelegramBadRequest

from config import (
    DATA_DIR, BANS_FILE, MUTES_FILE, WELCOME_FILE, RULES_FILE, UPDATES_FILE,
    DEFAULT_ADMINS, DEFAULT_WELCOME_TEXT, DEFAULT_WELCOME_PHOTO, DEFAULT_RULES, MAPS_FILE,
    CHANNEL_STATE_FILE
)

logger = logging.getLogger(__name__)


_file_locks: Dict[str, asyncio.Lock] = {}


def _get_file_lock(filepath: Path) -> asyncio.Lock:
    key = str(filepath)
    if key not in _file_locks:
        _file_locks[key] = asyncio.Lock()
    return _file_locks[key]


def _init_file_locks():
    """Инициализирует блокировки для всех известных файлов при старте."""
    known_files = [
        BANS_FILE, MUTES_FILE, WELCOME_FILE,
        RULES_FILE, UPDATES_FILE, MAPS_FILE, CHANNEL_STATE_FILE
    ]
    for f in known_files:
        key = str(f)
        if key not in _file_locks:
            _file_locks[key] = asyncio.Lock()


def init_data_files():
    """Создание директории и файлов данных при первом запуске."""
    DATA_DIR.mkdir(exist_ok=True)

    if not BANS_FILE.exists():
        _save_json_sync(BANS_FILE, {"chats": {}})

    if not MUTES_FILE.exists():
        _save_json_sync(MUTES_FILE, {"chats": {}})

    if not WELCOME_FILE.exists():
        _save_json_sync(WELCOME_FILE, {
            "chats": {},
            "default_text": DEFAULT_WELCOME_TEXT,
            "default_photo": DEFAULT_WELCOME_PHOTO
        })

    if not RULES_FILE.exists():
        _save_json_sync(RULES_FILE, {
            "chats": {},
            "default": DEFAULT_RULES
        })

    if not UPDATES_FILE.exists():
        _save_json_sync(UPDATES_FILE, {
            "enabled": False,
            "last_version": None,
            "last_check": None
        })

    if not CHANNEL_STATE_FILE.exists():
        _save_json_sync(CHANNEL_STATE_FILE, {
            "enabled": False,
            "last_post_id": 0,
        })

    _init_file_locks()


def _save_json_sync(filepath: Path, data: Dict[str, Any]):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_json(filepath: Path) -> Dict[str, Any]:
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


async def load_json_async(filepath: Path) -> Dict[str, Any]:
    """Асинхронное чтение JSON с блокировкой на файл."""
    lock = _get_file_lock(filepath)
    async with lock:
        try:
            async with aiofiles.open(filepath, "r", encoding="utf-8") as f:
                content = await f.read()
            return json.loads(content)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}


async def save_json_async(filepath: Path, data: Dict[str, Any]):
    """Асинхронная запись JSON с блокировкой на файл."""
    lock = _get_file_lock(filepath)
    async with lock:
        async with aiofiles.open(filepath, "w", encoding="utf-8") as f:
            await f.write(json.dumps(data, ensure_ascii=False, indent=2))


async def reply_in_topic(message: Message, text: str, **kwargs):
    """Универсальная функция ответа с HTML parse_mode."""
    from aiogram.enums import ParseMode
    kwargs.pop("parse_mode", None)
    await message.answer(text, parse_mode=ParseMode.HTML, **kwargs)


async def is_user_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    if user_id in DEFAULT_ADMINS:
        return True
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return isinstance(member, (ChatMemberAdministrator, ChatMemberOwner))
    except TelegramBadRequest:
        return False


async def bot_has_ban_rights(bot: Bot, chat_id: int) -> bool:
    try:
        bot_member = await bot.get_chat_member(chat_id, bot.id)
        if isinstance(bot_member, ChatMemberAdministrator):
            return bot_member.can_restrict_members
        return isinstance(bot_member, ChatMemberOwner)
    except TelegramBadRequest:
        return False


async def bot_has_mute_rights(bot: Bot, chat_id: int) -> bool:
    return await bot_has_ban_rights(bot, chat_id)


async def is_target_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return isinstance(member, (ChatMemberAdministrator, ChatMemberOwner))
    except TelegramBadRequest:
        return False


async def parse_user_target(bot: Bot, message: Message, args: str) -> Optional[Tuple[int, str]]:
    if message.reply_to_message:
        user = message.reply_to_message.from_user
        if user:
            return user.id, user.full_name

    if not args:
        return None

    parts = args.split()
    if not parts:
        return None

    target = parts[0]

    if target.startswith("@"):
        if message.entities:
            for entity in message.entities:
                if entity.type == "text_mention" and entity.user:
                    return entity.user.id, entity.user.full_name
        await reply_in_topic(
            message,
            "⚠️ Не удалось найти пользователя по @username. "
            "Используйте ответ на сообщение или числовой ID."
        )
        return None

    if target.lstrip("-").isdigit():
        user_id = int(target)
        try:
            chat_member = await bot.get_chat_member(message.chat.id, user_id)
            if chat_member.user:
                return user_id, chat_member.user.full_name
        except TelegramBadRequest:
            return None

    return None


def extract_args_without_user(args: str) -> str:
    if not args:
        return ""
    parts = args.split(maxsplit=1)
    if len(parts) < 2:
        return ""
    first = parts[0]
    if first.startswith("@") or first.lstrip("-").isdigit() or "t.me/" in first:
        return parts[1]
    return args


def parse_duration(text: str) -> Optional[int]:
    text = text.lower().strip()
    patterns = [
        (r"(\d+)\s*(?:час(?:а|ов)?|ч\b)", 3600),
        (r"(\d+)\s*(?:минут(?:а|ы|у)?|мин\b|м\b)", 60),
    ]
    total_seconds = 0
    found = False
    for pattern, multiplier in patterns:
        matches = re.findall(pattern, text)
        for match in matches:
            total_seconds += int(match) * multiplier
            found = True
    return total_seconds if found else None


def format_time_delta(seconds: int) -> str:
    """Форматирует количество секунд в читаемую строку на русском языке."""
    if seconds < 60:
        return f"{seconds} секунд"

    hours = seconds // 3600
    minutes = (seconds % 3600) // 60

    parts = []
    if hours > 0:
        parts.append(f"{hours} {pluralize(hours, 'час', 'часа', 'часов')}")
    if minutes > 0:
        parts.append(f"{minutes} {pluralize(minutes, 'минуту', 'минуты', 'минут')}")

    return " ".join(parts)


def format_duration(seconds: int) -> str:
    """Форматирует длительность в секундах в читаемую строку."""
    return format_time_delta(seconds)


def format_remaining_time(end_timestamp: float) -> str:
    """Форматирует оставшееся время до end_timestamp."""
    remaining = int(end_timestamp - datetime.now().timestamp())
    if remaining <= 0:
        return "истекло"
    return format_time_delta(remaining)


def format_last_check_delta(delta_seconds: int) -> str:
    """Форматирует прошедшее время с момента последней проверки."""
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


def pluralize(n: int, form1: str, form2: str, form5: str) -> str:
    """Возвращает нужную форму слова в зависимости от числа."""
    n = abs(n) % 100
    n1 = n % 10
    if 10 < n < 20:
        return form5
    if 1 < n1 < 5:
        return form2
    if n1 == 1:
        return form1
    return form5


async def add_ban(chat_id: int, user_id: int, user_name: str):
    data = await load_json_async(BANS_FILE)
    chat_key = str(chat_id)
    data.setdefault("chats", {}).setdefault(chat_key, {})
    data["chats"][chat_key][str(user_id)] = {
        "name": user_name,
        "banned_at": datetime.now().isoformat()
    }
    await save_json_async(BANS_FILE, data)


async def get_ban_list(chat_id: int) -> Dict[str, Dict]:
    data = await load_json_async(BANS_FILE)
    return data.get("chats", {}).get(str(chat_id), {})


async def remove_ban(chat_id: int, user_id: int):
    data = await load_json_async(BANS_FILE)
    chat_key = str(chat_id)
    if chat_key in data.get("chats", {}) and str(user_id) in data["chats"][chat_key]:
        del data["chats"][chat_key][str(user_id)]
        await save_json_async(BANS_FILE, data)


async def add_mute(chat_id: int, user_id: int, user_name: str, duration_seconds: int):
    """Сохраняет запись о муте пользователя."""
    if duration_seconds <= 0:
        raise ValueError(f"duration_seconds должен быть положительным, получено: {duration_seconds}")

    data = await load_json_async(MUTES_FILE)
    chat_key = str(chat_id)
    data.setdefault("chats", {}).setdefault(chat_key, {})
    end_time = datetime.now().timestamp() + duration_seconds
    data["chats"][chat_key][str(user_id)] = {
        "name": user_name,
        "end_time": end_time,
        "muted_at": datetime.now().isoformat()
    }
    await save_json_async(MUTES_FILE, data)


async def remove_mute(chat_id: int, user_id: int):
    data = await load_json_async(MUTES_FILE)
    chat_key = str(chat_id)
    if chat_key in data.get("chats", {}) and str(user_id) in data["chats"][chat_key]:
        del data["chats"][chat_key][str(user_id)]
        await save_json_async(MUTES_FILE, data)


async def get_mute_list(chat_id: int) -> Dict[str, Dict]:
    data = await load_json_async(MUTES_FILE)
    return data.get("chats", {}).get(str(chat_id), {})


async def get_all_mutes() -> Dict[str, Dict]:
    data = await load_json_async(MUTES_FILE)
    return data.get("chats", {})


async def get_welcome(chat_id: int) -> Tuple[str, str]:
    data = await load_json_async(WELCOME_FILE)
    chat_data = data.get("chats", {}).get(str(chat_id), {})
    text = chat_data.get("text", data.get("default_text", DEFAULT_WELCOME_TEXT))
    photo = chat_data.get("photo", data.get("default_photo", DEFAULT_WELCOME_PHOTO))
    return text, photo


async def set_welcome_text(chat_id: int, text: str):
    data = await load_json_async(WELCOME_FILE)
    data.setdefault("chats", {}).setdefault(str(chat_id), {})["text"] = text
    await save_json_async(WELCOME_FILE, data)


async def set_welcome_photo(chat_id: int, photo_url: str):
    data = await load_json_async(WELCOME_FILE)
    data.setdefault("chats", {}).setdefault(str(chat_id), {})["photo"] = photo_url
    await save_json_async(WELCOME_FILE, data)


def is_valid_image_url(url: str) -> bool:
    """Проверяет, является ли строка корректным URL изображения (jpg, jpeg, png)."""
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https"):
            return False
        return parsed.path.lower().endswith((".png", ".jpg", ".jpeg"))
    except Exception:
        return False


async def get_rules(chat_id: int) -> str:
    data = await load_json_async(RULES_FILE)
    return data.get("chats", {}).get(str(chat_id), data.get("default", DEFAULT_RULES))


async def set_rules(chat_id: int, text: str):
    data = await load_json_async(RULES_FILE)
    data.setdefault("chats", {})[str(chat_id)] = text
    await save_json_async(RULES_FILE, data)


class MuteScheduler:
    def __init__(self, bot: Bot):
        self.bot = bot
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self):
        self._running = True
        self._task = asyncio.create_task(self._check_mutes_loop())

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _check_mutes_loop(self):
        while self._running:
            try:
                await self._process_expired_mutes()
            except Exception as e:
                logger.error("Ошибка при проверке мутов: %s", e)
            await asyncio.sleep(30)

    async def _process_expired_mutes(self):
        now = datetime.now().timestamp()
        all_mutes = await get_all_mutes()

        for chat_id, users in all_mutes.items():
            for user_id, info in list(users.items()):
                if info.get("end_time", 0) <= now:
                    await self._unmute_user(int(chat_id), int(user_id))

    async def _unmute_user(self, chat_id: int, user_id: int):
        """Снимает мут с пользователя и удаляет запись только при успехе."""
        try:
            permissions = await self._get_chat_default_permissions(chat_id)
            await self.bot.restrict_chat_member(
                chat_id=chat_id,
                user_id=user_id,
                permissions=permissions
            )
            await remove_mute(chat_id, user_id)
        except TelegramBadRequest as e:
            logger.warning("TelegramBadRequest при размуте %s в чате %s: %s", user_id, chat_id, e)
            await remove_mute(chat_id, user_id)
        except Exception as e:
            logger.error("Ошибка при размуте %s в чате %s: %s", user_id, chat_id, e)

    async def _get_chat_default_permissions(self, chat_id: int) -> ChatPermissions:
        """
        Возвращает реальные дефолтные права чата, чтобы при размуте
        не выдавать пользователю прав больше, чем есть у остальных участников.
        Если получить настройки чата не удалось — используется безопасный fallback.
        """
        try:
            chat = await self.bot.get_chat(chat_id)
            if chat.permissions:
                return chat.permissions
        except Exception as e:
            logger.warning(
                "Не удалось получить permissions чата %s, используется fallback: %s",
                chat_id, e
            )
        return ChatPermissions(
            can_send_messages=True,
            can_send_audios=True,
            can_send_documents=True,
            can_send_photos=True,
            can_send_videos=True,
            can_send_video_notes=True,
            can_send_voice_notes=True,
            can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
            can_change_info=False,
            can_invite_users=True,
            can_pin_messages=False,
            can_manage_topics=False
        )