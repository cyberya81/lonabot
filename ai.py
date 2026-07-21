"""
Модуль отыгрыша персонажей через нейросеть (Groq API).
"""
import re
import time
import asyncio
import logging
from typing import Optional, Dict, Any, List

import aiohttp
from aiogram import Bot, Router, F
from aiogram.types import Message
from aiogram.enums import ChatType

from config import (
    GROQ_API_KEY, GROQ_API_URL, GROQ_MODEL,
    AI_CHARACTERS_FILE, AI_MEMORY_FILE,
    AI_GLOBAL_COOLDOWN, AI_MAX_HISTORY_MESSAGES,
    AI_MAX_TOKENS, AI_TEMPERATURE,
    AI_REQUEST_TIMEOUT, AI_REMINDER_INTERVAL,
)
from utils import load_json_async, save_json_async, reply_in_topic

logger = logging.getLogger(__name__)

ai_router = Router()
ai_router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))

MAX_ANSWER_LENGTH = 4000
DEFAULT_MAX_ACTIONS = 1  # сколько *действий* разрешено в одной реплике по умолчанию

ACTION_RE = re.compile(r"\*[^*]+\*")

# --- Глобальный кулдаун на все AI-запросы ---
_last_request_time: float = 0.0
_rate_lock = asyncio.Lock()


async def _check_global_cooldown() -> Optional[float]:
    """
    Проверяет глобальный интервал между запросами к нейросети.
    Возвращает None, если запрос можно выполнить сейчас,
    иначе — сколько секунд осталось подождать.
    """
    global _last_request_time
    async with _rate_lock:
        now = time.monotonic()
        elapsed = now - _last_request_time
        if elapsed < AI_GLOBAL_COOLDOWN:
            return round(AI_GLOBAL_COOLDOWN - elapsed, 1)
        _last_request_time = now
        return None


# --- Работа с персонажами и памятью ---
async def load_characters() -> Dict[str, Any]:
    try:
        data = await load_json_async(AI_CHARACTERS_FILE)
        return data or {}
    except Exception as e:
        logger.error("Не удалось загрузить характер %s", e)
        return {}


async def load_memory() -> Dict[str, Any]:
    try:
        data = await load_json_async(AI_MEMORY_FILE)
        return data or {}
    except Exception:
        return {}


async def save_memory(data: Dict[str, Any]):
    await save_json_async(AI_MEMORY_FILE, data)


def _memory_key(chat_id: int, user_id: int) -> str:
    return f"{chat_id}:{user_id}"


# --- Постобработка ответа модели ---
def _limit_actions(text: str, max_actions: int) -> str:
    """Оставляет не больше max_actions действий вида *...* в тексте, лишние вырезает."""
    if max_actions is None or max_actions < 0:
        return text

    count = 0

    def _replace(match: re.Match) -> str:
        nonlocal count
        count += 1
        return match.group(0) if count <= max_actions else ""

    result = ACTION_RE.sub(_replace, text)
    result = re.sub(r"[ \t]{2,}", " ", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def _apply_corrections(text: str, corrections: List[Dict[str, str]]) -> str:
    """Применяет regex-исправления типичных ошибок модели (заданы в characters.json)."""
    for rule in corrections or []:
        pattern = rule.get("pattern")
        replacement = rule.get("replace", "")
        if not pattern:
            continue
        try:
            text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
        except re.error as e:
            logger.error("Некорректный regex в corrections '%s': %s", pattern, e)
    return text


def _postprocess_answer(answer: str, character: Dict[str, Any]) -> str:
    max_actions = character.get("max_actions", DEFAULT_MAX_ACTIONS)
    answer = _limit_actions(answer, max_actions)
    answer = _apply_corrections(answer, character.get("corrections", []))
    return answer


# --- Запрос к Groq API ---
async def ask_groq(
    session: aiohttp.ClientSession,
    system_prompt: str,
    history: List[Dict[str, str]],
    user_message: str,
    max_tokens: int = AI_MAX_TOKENS,
    temperature: float = AI_TEMPERATURE,
    inject_reminder: bool = False,
) -> Optional[str]:
    """
    inject_reminder=True — повторно вставляет системный промпт ближе к концу
    контекста (recency-эффект), чтобы модель не "забывала" правила персонажа
    в длинных диалогах.
    """
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(history)

    if inject_reminder:
        messages.append({"role": "system", "content": system_prompt})

    messages.append({"role": "user", "content": user_message})

    payload = {
        "model": GROQ_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    timeout = aiohttp.ClientTimeout(total=AI_REQUEST_TIMEOUT)

    try:
        async with session.post(GROQ_API_URL, json=payload, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                text = await resp.text()
                logger.error("Ошибка API %s: %s", resp.status, text)
                return None
            data = await resp.json()
            answer = data["choices"][0]["message"]["content"].strip()
            if len(answer) > MAX_ANSWER_LENGTH:
                answer = answer[:MAX_ANSWER_LENGTH] + "…"
            return answer
    except asyncio.TimeoutError:
        logger.error("API: таймаут ответа")
        return None
    except Exception as e:
        logger.error("API: исключение: %s", e)
        return None


# --- Хендлеры ---
START_RE = re.compile(r"^!ии\s+(\S+)\s+([\s\S]+)$", flags=re.IGNORECASE)


@ai_router.message(F.text.regexp(r"^!персонажи$", flags=re.IGNORECASE))
async def list_characters_handler(message: Message):
    characters = await load_characters()
    if not characters:
        await reply_in_topic(message, "❌ Список персонажей пуст.")
        return

    lines = ["🎭 <b>Доступные персонажи:</b>"]
    for key, data in characters.items():
        name = data.get("name", key)
        lines.append(f"• <code>{key}</code> — {name}")
    lines.append("\nИспользование: <code>!ии ключ сообщение</code>")
    await reply_in_topic(message, "\n".join(lines))


@ai_router.message(F.text.regexp(r"^!забыть$", flags=re.IGNORECASE))
async def forget_handler(message: Message):
    memory = await load_memory()
    key = _memory_key(message.chat.id, message.from_user.id)
    if key in memory:
        del memory[key]
        await save_memory(memory)
        await reply_in_topic(message, "🧹 Кокона всё забыла.")
    else:
        await reply_in_topic(message, "ℹ️ У вас нет активного диалога с персонажем.")


@ai_router.message(F.text.regexp(r"^!ии\s+\S+\s+[\s\S]+$", flags=re.IGNORECASE))
async def start_ai_dialog_handler(message: Message, http_session: aiohttp.ClientSession, bot: Bot):
    match = START_RE.match(message.text)
    if not match:
        return

    character_key = match.group(1).lower()
    user_text = match.group(2).strip()

    characters = await load_characters()
    character = characters.get(character_key)
    if not character:
        await reply_in_topic(
            message,
            f"❌ Персонаж «{character_key}» не найден. Список: !персонажи"
        )
        return

    wait = await _check_global_cooldown()
    if wait is not None:
        await reply_in_topic(message, f"⏳ Подождите {wait} сек. перед следующим запросом к ИИ.")
        return

    await bot.send_chat_action(message.chat.id, "typing")

    system_prompt = character.get("prompt", "")
    max_tokens = character.get("max_tokens", AI_MAX_TOKENS)
    temperature = character.get("temperature", AI_TEMPERATURE)

    answer = await ask_groq(
        http_session, system_prompt, [], user_text,
        max_tokens=max_tokens,
        temperature=temperature,
    )
    if answer is None:
        await reply_in_topic(message, "❌ Кокона сломалась. Смотри логи.")
        return

    answer = _postprocess_answer(answer, character)

    memory = await load_memory()
    key = _memory_key(message.chat.id, message.from_user.id)
    memory[key] = {
        "character": character_key,
        "turns": 1,
        "history": [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": answer},
        ],
    }
    await save_memory(memory)

    await reply_in_topic(message, answer)


@ai_router.message(F.reply_to_message, F.text)
async def continue_ai_dialog_handler(message: Message, http_session: aiohttp.ClientSession, bot: Bot):
    # Пропускаем команды модуля, чтобы не сработать дважды
    if re.match(r"^!(ии|персонажи|забыть)\b", message.text, flags=re.IGNORECASE):
        return

    replied = message.reply_to_message
    if not replied or not replied.from_user or replied.from_user.id != bot.id:
        return

    memory = await load_memory()
    key = _memory_key(message.chat.id, message.from_user.id)
    entry = memory.get(key)
    if not entry:
        return  # нет активного диалога — просто игнорируем reply

    characters = await load_characters()
    character = characters.get(entry["character"])
    if not character:
        return

    wait = await _check_global_cooldown()
    if wait is not None:
        await reply_in_topic(message, f"⏳ Подожди {wait} сек. перед следующим вопросом.")
        return

    await bot.send_chat_action(message.chat.id, "typing")

    system_prompt = character.get("prompt", "")
    max_tokens = character.get("max_tokens", AI_MAX_TOKENS)
    temperature = character.get("temperature", AI_TEMPERATURE)
    history = entry.get("history", [])[-AI_MAX_HISTORY_MESSAGES * 2:]
    user_text = message.text.strip()

    turns = entry.get("turns", 0)
    inject_reminder = turns > 0 and turns % AI_REMINDER_INTERVAL == 0

    answer = await ask_groq(
        http_session, system_prompt, history, user_text,
        max_tokens=max_tokens,
        temperature=temperature,
        inject_reminder=inject_reminder,
    )
    if answer is None:
        await reply_in_topic(message, "❌ Кокона сломалась. Смотри логи.")
        return

    answer = _postprocess_answer(answer, character)

    history.append({"role": "user", "content": user_text})
    history.append({"role": "assistant", "content": answer})
    entry["history"] = history[-AI_MAX_HISTORY_MESSAGES * 2:]
    entry["turns"] = turns + 1
    memory[key] = entry
    await save_memory(memory)

    await reply_in_topic(message, answer)