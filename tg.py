"""
Пересылка постов из Telegram-канала в тему чата
"""
import html
import re
import logging
import asyncio
from typing import Optional, List

from aiogram import Bot, Router, F
from aiogram.types import Message, MessageEntity, InlineKeyboardMarkup, InlineKeyboardButton, InputMediaPhoto
from aiogram.enums import ParseMode, ChatType
from aiogram.exceptions import TelegramRetryAfter

from config import (
    CHANNEL_HASHTAGS,
    CHANNEL_TARGET_CHAT_ID,
    CHANNEL_TARGET_THREAD_ID,
    CHANNEL_STATE_FILE
)
from utils import (
    load_json_async, update_json_async,
    reply_in_topic, is_user_admin,
)

logger = logging.getLogger(__name__)

tg_router = Router()
tg_router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))

MAX_CAPTION_LENGTH = 1024
MAX_MESSAGE_LENGTH = 4096

# Через сколько секунд ждём все апдейты одной media group
MEDIA_GROUP_COLLECT_TIMEOUT = 3

# Через сколько секунд отправить пост без фото, если фото так и не пришло
PHOTO_WAIT_TIMEOUT = 10


# ============== Состояние ==============

async def get_channel_settings() -> dict:
    return await load_json_async(CHANNEL_STATE_FILE)


async def set_channel_enabled(enabled: bool):
    def _mut(data: dict):
        data["enabled"] = enabled
    await update_json_async(CHANNEL_STATE_FILE, _mut)


async def save_last_post_id(post_id: int):
    def _mut(data: dict):
        # Апдейты с фото могут прийти после текста с большим message_id.
        # Не понижаем watermark, иначе старые посты могут отправиться повторно.
        data["last_post_id"] = max(int(data.get("last_post_id", 0)), post_id)
    await update_json_async(CHANNEL_STATE_FILE, _mut)


# ============== Фильтрация ==============

def has_required_hashtag(text: str) -> bool:
    if not text:
        return False
    found = re.findall(r"#\w+(?:@\w+)?", text, flags=re.UNICODE)
    found_lower = {tag.lower() for tag in found}
    return bool(found_lower & {tag.lower() for tag in CHANNEL_HASHTAGS})


def strip_hashtags(text: str) -> str:
    for tag in CHANNEL_HASHTAGS:
        text = re.sub(re.escape(tag), "", text, flags=re.IGNORECASE)
    text = re.sub(r'[ \t]+(\r?\n)', r'\1', text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_source_from_entities(
        text: str,
        entities: Optional[List[MessageEntity]],
) -> tuple[Optional[str], str]:
    if not entities:
        return None, text

    text_utf16 = text.encode("utf-16-le")
    source_url = None

    for entity in entities:
        if entity.type != "text_link":
            continue
        url: str = entity.url or ""
        if "vk.com/wall-" not in url:
            continue

        source_url = url
        start = entity.offset * 2
        end = (entity.offset + entity.length) * 2
        text_utf16 = text_utf16[:start] + text_utf16[end:]
        break

    cleaned = text_utf16.decode("utf-16-le")
    cleaned = re.sub(r'\[\s*\]|\(\s*\)', '', cleaned)
    return source_url, cleaned.strip()


# ============== Форматирование ==============

def format_post(text: str) -> str:
    return html.escape(text)


def add_post_footer(text: str) -> str:
    return text + "\n\n⋆ ˚｡⋆"


def prepare_post_text(
    raw_text: str,
    entities: Optional[List[MessageEntity]]
) -> tuple[Optional[str], str]:
    source_url, text_no_link = extract_source_from_entities(raw_text, entities)
    clean_text = strip_hashtags(text_no_link)
    formatted = format_post(clean_text)
    formatted = add_post_footer(formatted)
    return source_url, formatted


# ============== Разбивка текста ==============

def _find_cut_point(text: str, limit: int) -> int:
    """Позиция разреза не более limit символов, по последнему пробелу/переносу."""
    if len(text) <= limit:
        return len(text)
    chunk = text[:limit]
    cut = max(chunk.rfind("\n"), chunk.rfind(" "))
    return cut if cut != -1 else limit


def split_text_into_chunks(text: str, limit: int) -> List[str]:
    """Делит текст на чанки не длиннее limit по границам слов."""
    chunks: List[str] = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = _find_cut_point(remaining, limit)
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return chunks


# ============== Клавиатура ==============

def make_source_keyboard(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗 Источник", url=url)]
    ])


# ============== Отправка ==============

async def _tg_call(func, *args, **kwargs):
    """Повторяет вызов Bot API при FloodWait."""
    for _ in range(4):
        try:
            return await func(*args, **kwargs)
        except TelegramRetryAfter as e:
            logger.warning("FloodWait %ss, жду", e.retry_after)
            await asyncio.sleep(e.retry_after + 0.3)
    return await func(*args, **kwargs)


async def send_post(
    bot: Bot,
    photo_file_ids: Optional[List[str]],
    text: str,
    source_url: Optional[str],
):
    """
    Логика отправки:

    Нет фото:
      → текст чанками, кнопка на последнем.

    Одно фото, текст <= 1024:
      → send_photo(caption=текст, reply_markup=кнопка).

    Одно фото, текст > 1024:
      → send_photo(без caption), потом текст чанками, кнопка на последнем.

    Несколько фото, текст <= 1024:
      → send_media_group(caption на последнем фото), кнопка отдельным сообщением.

    Несколько фото, текст > 1024:
      → send_media_group(без caption), потом текст чанками, кнопка на последнем.
    """
    common_kwargs = dict(
        chat_id=CHANNEL_TARGET_CHAT_ID,
        message_thread_id=CHANNEL_TARGET_THREAD_ID,
        parse_mode=ParseMode.HTML,
    )

    keyboard = make_source_keyboard(source_url) if source_url else None
    has_photos = bool(photo_file_ids)
    multi_photo = has_photos and len(photo_file_ids) > 1
    fits_caption = len(text) <= MAX_CAPTION_LENGTH

    # ── Нет фото ────────────────────────────────────────────────────────────
    if not has_photos:
        await _send_text_chunks(bot, text, keyboard, common_kwargs)
        return

    # ── Одно фото ───────────────────────────────────────────────────────────
    if not multi_photo:
        if fits_caption:
            await _tg_call(
                bot.send_photo,
                photo=photo_file_ids[0],
                caption=text,
                reply_markup=keyboard,
                **common_kwargs,
            )
        else:
            await _tg_call(
                bot.send_photo,
                photo=photo_file_ids[0],
                **common_kwargs,
            )
            await asyncio.sleep(0.3)
            await _send_text_chunks(bot, text, keyboard, common_kwargs)
        return

    # ── Несколько фото ──────────────────────────────────────────────────────
    if fits_caption:
        # Caption на последнем фото, кнопку — отдельным сообщением
        media = [InputMediaPhoto(media=fid) for fid in photo_file_ids[:-1]]
        media.append(InputMediaPhoto(
            media=photo_file_ids[-1],
            caption=text,
            parse_mode=ParseMode.HTML,
        ))
        await _tg_call(
            bot.send_media_group,
            media=media,
            chat_id=CHANNEL_TARGET_CHAT_ID,
            message_thread_id=CHANNEL_TARGET_THREAD_ID,
        )
        if keyboard:
            await asyncio.sleep(0.3)
            await _tg_call(
                bot.send_message,
                text="🔗 Источник",
                reply_markup=keyboard,
                **common_kwargs,
            )
    else:
        # Сначала фото без текста, потом текст чанками с кнопкой
        media = [InputMediaPhoto(media=fid) for fid in photo_file_ids]
        await _tg_call(
            bot.send_media_group,
            media=media,
            chat_id=CHANNEL_TARGET_CHAT_ID,
            message_thread_id=CHANNEL_TARGET_THREAD_ID,
        )
        await asyncio.sleep(0.3)
        await _send_text_chunks(bot, text, keyboard, common_kwargs)


async def _send_text_chunks(
    bot: Bot,
    text: str,
    keyboard: Optional[InlineKeyboardMarkup],
    common_kwargs: dict,
):
    """Отправляет текст чанками, кнопка на последнем."""
    chunks = split_text_into_chunks(text, MAX_MESSAGE_LENGTH)
    if not chunks:
        return
    for i, chunk in enumerate(chunks):
        if i > 0:
            await asyncio.sleep(0.3)
        await _tg_call(
            bot.send_message,
            text=chunk,
            reply_markup=keyboard if i == len(chunks) - 1 else None,
            **common_kwargs,
        )


# ============== ChannelWatcher ==============

class ChannelWatcher:
    def __init__(self, bot: Bot):
        self.bot = bot
        self._media_groups: dict = {}
        self._pending_posts: dict = {}
        self._tasks: set = set()

    def _track(self, task: asyncio.Task) -> asyncio.Task:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def stop(self):
        for group in list(self._media_groups.values()):
            task = group.get("task")
            if task and not task.done():
                task.cancel()
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._media_groups.clear()
        self._pending_posts.clear()

    async def handle_post(self, message: Message):
        """Точка входа для каждого channel_post апдейта."""
        settings = await get_channel_settings()
        if not settings.get("enabled", False):
            logger.info("Пропуск поста %d: пересылка канала выключена", message.message_id)
            return

        last_post_id = settings.get("last_post_id", 0)
        if message.message_id <= last_post_id:
            logger.info(
                "Пропуск поста %d: уже обработан (last_post_id=%d)",
                message.message_id, last_post_id,
            )
            return

        # Любое сообщение с media_group_id обрабатываем через буфер
        if message.media_group_id:
            await self._handle_media_group_update(message)
            return

        # Одиночные сообщения
        await self._handle_single_message(message)

    # ── Media group ─────────────────────────────────────────────────────────

    async def _handle_media_group_update(self, message: Message):
        """
        Каждый апдейт media group буферизируем.
        Текст (caption) может быть только в одном апдейте группы.
        Ждём MEDIA_GROUP_COLLECT_TIMEOUT секунд после последнего апдейта.
        """
        group_id = message.media_group_id
        raw_text = message.caption or ""
        entities = message.caption_entities or []

        if group_id not in self._media_groups:
            # Проверяем: есть ли pending-пост, к которому эта группа может относиться
            # (догоняющая media group без хэштегов)
            pending_id = None
            if not has_required_hashtag(raw_text):
                pending_id = self._find_best_pending()

            self._media_groups[group_id] = {
                "photos": [],
                "text": None,
                "source_url": None,
                "message_id": message.message_id,
                "has_hashtag": False,
                "pending_post_id": pending_id,  # None если это самостоятельный пост
                "task": None,
            }

            if pending_id is not None:
                logger.debug(
                    "Media group %s определена как догоняющая к посту %d",
                    group_id, pending_id
                )

        group = self._media_groups[group_id]

        # Фото добавляем из каждого апдейта
        if message.photo:
            group["photos"].append(message.photo[-1].file_id)

        # Текст берём из того апдейта, где он есть
        if raw_text and not group["text"]:
            if has_required_hashtag(raw_text):
                group["has_hashtag"] = True
                group["pending_post_id"] = None  # Это самостоятельный пост, не догоняющий
                source_url, formatted = prepare_post_text(raw_text, entities)
                group["text"] = formatted
                group["source_url"] = source_url

        group["message_id"] = max(group["message_id"], message.message_id)

        # Перезапускаем таймер сброса
        existing = group.get("task")
        if existing and not existing.done():
            existing.cancel()
        group["task"] = self._track(asyncio.create_task(
            self._flush_media_group(group_id)
        ))

    async def _flush_media_group(self, group_id: str):
        """Ждём паузу, затем отправляем собранную group."""
        await asyncio.sleep(MEDIA_GROUP_COLLECT_TIMEOUT)

        group = self._media_groups.pop(group_id, None)
        if not group:
            return

        # ── Случай 1: догоняющая media group к pending-посту ────────────────
        pending_id = group.get("pending_post_id")
        if pending_id is not None:
            post_data = self._pending_posts.pop(pending_id, None)
            if post_data is None:
                # Pending уже был отправлен по таймауту — ничего не делаем
                logger.debug(
                    "Pending-пост %d уже отправлен, догоняющая media group %s игнорируется",
                    pending_id, group_id
                )
                return

            logger.info(
                "Прикрепляем догоняющую media group %s (%d фото) к посту %d",
                group_id, len(group["photos"]), pending_id
            )
            if await self._publish(
                group["message_id"],
                group["photos"] or None,
                post_data["text"],
                post_data["source_url"],
            ):
                logger.info("Пост %d опубликован с догоняющей media group", pending_id)
            return

        # ── Случай 2: самостоятельный пост (должен иметь хэштег) ────────────
        if not group["has_hashtag"]:
            logger.info(
                "Пропуск media group %s: отсутствует разрешённый хэштег", group_id
            )
            await save_last_post_id(group["message_id"])
            return

        logger.info(
            "Отправляем media group %s (%d фото), пост %d",
            group_id, len(group["photos"]), group["message_id"]
        )
        await self._publish(
            group["message_id"],
            group["photos"] or None,
            group["text"] or "",
            group["source_url"],
        )

    # ── Одиночные сообщения ─────────────────────────────────────────────────

    async def _handle_single_message(self, message: Message):
        raw_text = message.text or message.caption or ""
        entities = message.entities or message.caption_entities or []

        # Фото без хэштегов — возможно догоняющее фото к предыдущему тексту
        if message.photo and not has_required_hashtag(raw_text):
            await self._try_attach_photo_to_pending(message)
            return

        # Нет хэштегов — пропускаем
        if not has_required_hashtag(raw_text):
            logger.info(
                "Пропуск поста %d: отсутствует разрешённый хэштег",
                message.message_id,
            )
            await save_last_post_id(message.message_id)
            return

        source_url, formatted_text = prepare_post_text(raw_text, entities)

        if message.photo:
            # Одиночное фото сразу с текстом
            await self._publish(
                message.message_id,
                [message.photo[-1].file_id],
                formatted_text,
                source_url,
            )
        else:
            # Только текст — ждём фото
            logger.info(
                "Пост %d сохранён в ожидании фото (длина: %d)",
                message.message_id, len(formatted_text)
            )
            self._add_pending(message.message_id, formatted_text, source_url)
            self._track(asyncio.create_task(self._timeout_pending(message.message_id)))

    # ── Pending (текст без фото) ─────────────────────────────────────────────

    def _add_pending(self, msg_id: int, text: str, source_url: Optional[str]):
        self._pending_posts[msg_id] = {
            "text": text,
            "source_url": source_url,
            "timestamp": asyncio.get_event_loop().time(),
            "photos": [],
        }

    def _find_best_pending(self) -> Optional[int]:
        """Возвращает message_id самого свежего pending-поста в допустимом окне."""
        now = asyncio.get_event_loop().time()
        best_id = None
        best_time = None
        for msg_id, data in self._pending_posts.items():
            age = now - data["timestamp"]
            if age < PHOTO_WAIT_TIMEOUT * 3:
                if best_time is None or data["timestamp"] > best_time:
                    best_id = msg_id
                    best_time = data["timestamp"]
        return best_id

    async def _try_attach_photo_to_pending(self, message: Message):
        """Прикрепляет одиночное фото к ожидающему посту."""
        best_id = self._find_best_pending()
        if best_id is None:
            logger.info(
                "Пропуск фото-поста %d: отсутствует разрешённый хэштег "
                "и нет ожидающего текста",
                message.message_id
            )
            return

        post_data = self._pending_posts.pop(best_id)
        photo_file_id = message.photo[-1].file_id

        logger.info(
            "Прикрепляем фото %d к посту %d",
            message.message_id, best_id
        )
        await self._publish(
            message.message_id,
            [photo_file_id],
            post_data["text"],
            post_data["source_url"],
        )

    async def _timeout_pending(self, post_id: int):
        """Отправляет пост без фото если за PHOTO_WAIT_TIMEOUT секунд фото не пришло."""
        await asyncio.sleep(PHOTO_WAIT_TIMEOUT)

        if post_id not in self._pending_posts:
            return  # Уже отправлен с фото

        post_data = self._pending_posts.pop(post_id)
        logger.info("Таймаут для поста %d — отправляем без фото", post_id)

        if await self._publish(
            post_id, None, post_data["text"], post_data["source_url"]
        ):
            logger.info("Пост %d опубликован без фото", post_id)

    # ── Публикация ───────────────────────────────────────────────────────────

    async def _publish(
        self,
        message_id: int,
        photo_file_ids: Optional[List[str]],
        text: str,
        source_url: Optional[str],
    ) -> bool:
        """Публикует и сохраняет watermark только после подтверждённого успеха."""
        for attempt in range(1, 4):
            try:
                await send_post(self.bot, photo_file_ids, text, source_url)
                logger.info("Пост %d опубликован", message_id)
                await save_last_post_id(message_id)
                return True
            except Exception as e:
                logger.error(
                    "Ошибка отправки поста %d (попытка %d/3): %s",
                    message_id, attempt, e,
                )
                if attempt < 3:
                    await asyncio.sleep(attempt)
        return False


# ============== Хэндлеры управления ==============

@tg_router.message(F.text.regexp(r"^\+канал$", flags=re.IGNORECASE))
async def enable_channel_handler(message: Message, bot: Bot):
    if not await is_user_admin(bot, message.chat.id, message.from_user.id):
        return
    await set_channel_enabled(True)
    await reply_in_topic(message, "✅ Пересылка постов из канала включена.")


@tg_router.message(F.text.regexp(r"^-канал$", flags=re.IGNORECASE))
async def disable_channel_handler(message: Message, bot: Bot):
    if not await is_user_admin(bot, message.chat.id, message.from_user.id):
        return
    await set_channel_enabled(False)
    await reply_in_topic(message, "❌ Пересылка постов из канала выключена.")


@tg_router.message(F.text.regexp(r"^канал\??$", flags=re.IGNORECASE))
async def channel_status_handler(message: Message, bot: Bot):
    if not await is_user_admin(bot, message.chat.id, message.from_user.id):
        return
    settings = await get_channel_settings()
    enabled = settings.get("enabled", False)
    last_post_id = settings.get("last_post_id", "—")
    status = "включена ✅" if enabled else "выключена ❌"
    text = (
        f"📡 <b>Пересылка канала:</b> {status}\n"
        f"🆔 <b>Последний пост:</b> {last_post_id}"
    )
    await reply_in_topic(message, text)
