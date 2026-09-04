"""
Модуль отыгрыша персонажей через нейросеть (Groq API).
"""
import html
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
    LLM_API_KEY, LLM_API_URL, LLM_MODEL,
    AI_CHARACTERS_FILE, AI_MEMORY_FILE,
    AI_GLOBAL_COOLDOWN, AI_MAX_HISTORY_MESSAGES,
    AI_MAX_TOKENS, AI_TEMPERATURE,
    AI_REQUEST_TIMEOUT, AI_REMINDER_INTERVAL,
)
from utils import load_json_async, update_json_async, reply_in_topic

logger = logging.getLogger(__name__)

ai_router = Router()
ai_router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))

MAX_ANSWER_LENGTH = 4000
DEFAULT_MAX_ACTIONS = 1
MAX_TRACKED_AI_MESSAGES = 20

ACTION_RE = re.compile(r"\*[^*]+\*")
FALLBACK_REPLY = "Кокона не знает. Ву-мяу."

_last_request_time: Dict[int, float] = {}
_rate_lock = asyncio.Lock()


async def _check_user_cooldown(user_id: int) -> Optional[float]:
    async with _rate_lock:
        now = time.monotonic()
        last = _last_request_time.get(user_id, 0.0)
        elapsed = now - last
        if elapsed < AI_GLOBAL_COOLDOWN:
            return round(AI_GLOBAL_COOLDOWN - elapsed, 1)
        _last_request_time[user_id] = now
        return None


async def load_characters() -> Dict[str, Any]:
    try:
        data = await load_json_async(AI_CHARACTERS_FILE)
        return data or {}
    except Exception as e:
        logger.error("Не удалось загрузить характеры: %s", e)
        return {}


async def load_memory() -> Dict[str, Any]:
    try:
        data = await load_json_async(AI_MEMORY_FILE)
        return data or {}
    except Exception:
        return {}


def _memory_key(chat_id: int, user_id: int) -> str:
    return f"{chat_id}:{user_id}"


def _limit_actions(text: str, max_actions: int) -> str:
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
    return answer.strip()


def _extract_answer(data: Dict[str, Any]) -> Optional[str]:
    try:
        choice = data["choices"][0]
        message = choice.get("message") or {}
    except (KeyError, IndexError, TypeError):
        return None
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    answer = str(content).strip()
    if answer:
        return answer
    usage = data.get("usage") or {}
    logger.error(
        "API: пустой content finish=%s usage=%s keys=%s",
        choice.get("finish_reason"),
        usage,
        list(message.keys()),
    )
    return None


def _llm_headers() -> Dict[str, str]:
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }
    if "openrouter.ai" in LLM_API_URL:
        headers["HTTP-Referer"] = "https://lonarpg.online"
        headers["X-Title"] = "LonaRPG Community Bot"
    return headers


def _is_gpt_oss(model: str) -> bool:
    return "gpt-oss" in (model or "").lower()


async def ask_groq(
    session: aiohttp.ClientSession,
    system_prompt: str,
    history: List[Dict[str, str]],
    user_message: str,
    max_tokens: int = AI_MAX_TOKENS,
    temperature: float = AI_TEMPERATURE,
    inject_reminder: bool = False,
) -> Optional[str]:
    if not LLM_API_KEY:
        logger.error("LLM_API_KEY / GROQ_API_KEY не задан")
        return None

    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(
        {"role": item["role"], "content": item["content"]}
        for item in history
        if item.get("role") in ("user", "assistant") and item.get("content")
    )
    if inject_reminder:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_message})

    token_limit = max(int(max_tokens), 1024) if _is_gpt_oss(LLM_MODEL) else int(max_tokens)
    payload: Dict[str, Any] = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": token_limit,
    }
    if _is_gpt_oss(LLM_MODEL):
        payload["include_reasoning"] = False
        payload["reasoning_effort"] = "low"

    headers = _llm_headers()
    timeout = aiohttp.ClientTimeout(total=AI_REQUEST_TIMEOUT)

    for attempt in range(3):
        try:
            async with session.post(
                LLM_API_URL, json=payload, headers=headers, timeout=timeout
            ) as resp:
                if resp.status == 429:
                    retry_after = float(resp.headers.get("Retry-After", "2"))
                    logger.warning("LLM 429, повтор через %.1fs", retry_after)
                    await asyncio.sleep(min(retry_after, 10))
                    continue
                if resp.status != 200:
                    text = await resp.text()
                    logger.error("Ошибка API %s: %s", resp.status, text)
                    return None
                data = await resp.json()
                answer = _extract_answer(data)
                if not answer:
                    if attempt < 2:
                        payload["max_tokens"] = max(token_limit, 2048)
                        logger.warning("API: пустой content, повтор")
                        continue
                    return None
                if len(answer) > MAX_ANSWER_LENGTH:
                    cut = answer[:MAX_ANSWER_LENGTH]
                    last_nl = cut.rfind("\n")
                    if last_nl > MAX_ANSWER_LENGTH // 2:
                        cut = cut[:last_nl]
                    answer = cut + "…"
                return answer
        except asyncio.TimeoutError:
            logger.error("API: таймаут ответа")
            return None
        except Exception as e:
            logger.error("API: исключение: %s", e)
            return None
    return None


async def _generate_reply(
    session: aiohttp.ClientSession,
    character: Dict[str, Any],
    history: List[Dict[str, str]],
    user_text: str,
    turns: int = 0,
) -> str:
    system_prompt = character.get("prompt", "")
    max_tokens = character.get("max_tokens", AI_MAX_TOKENS)
    temperature = character.get("temperature", AI_TEMPERATURE)
    max_history = int(character.get("max_history") or AI_MAX_HISTORY_MESSAGES)
    clipped = history[-max_history * 2:]
    inject_reminder = turns > 0 and turns % AI_REMINDER_INTERVAL == 0

    answer = await ask_groq(
        session, system_prompt, clipped, user_text,
        max_tokens=max_tokens,
        temperature=temperature,
        inject_reminder=inject_reminder,
    )
    if answer:
        answer = _postprocess_answer(answer, character)
    if not answer:
        return FALLBACK_REPLY
    return answer


async def _store_dialog(key: str, entry: Dict[str, Any]):
    def _mut(data: Dict[str, Any]):
        data[key] = entry
    await update_json_async(AI_MEMORY_FILE, _mut)


async def _send_ai_reply(message: Message, answer: str, key: str, entry: Dict[str, Any]):
    sent = await reply_in_topic(message, html.escape(answer))
    if sent is not None:
        ids = list(entry.get("bot_message_ids") or [])
        ids.append(sent.message_id)
        entry["bot_message_ids"] = ids[-MAX_TRACKED_AI_MESSAGES:]
        await _store_dialog(key, entry)
    return sent


START_RE = re.compile(r"^!ии\s+(\S+)\s+([\s\S]+)$", flags=re.IGNORECASE)


@ai_router.message(F.text.regexp(r"^!персонажи$", flags=re.IGNORECASE))
async def list_characters_handler(message: Message):
    characters = await load_characters()
    if not characters:
        await reply_in_topic(message, "❌ Список персонажей пуст.")
        return

    lines = ["🎭 <b>Доступные персонажи:</b>"]
    for key, data in characters.items():
        name = html.escape(str(data.get("name", key)))
        lines.append(f"• <code>{html.escape(str(key))}</code> — {name}")
    lines.append("\nИспользование: <code>!ии ключ сообщение</code>")
    await reply_in_topic(message, "\n".join(lines))


@ai_router.message(F.text.regexp(r"^!забыть$", flags=re.IGNORECASE))
async def forget_handler(message: Message):
    key = _memory_key(message.chat.id, message.from_user.id)

    def _mut(data: Dict[str, Any]):
        return data.pop(key, None) is not None

    existed = await update_json_async(AI_MEMORY_FILE, _mut)
    if existed:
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
            f"❌ Персонаж «{html.escape(character_key)}» не найден. Список: !персонажи"
        )
        return

    wait = await _check_user_cooldown(message.from_user.id)
    if wait is not None:
        await reply_in_topic(message, f"⏳ Подождите {wait} сек. перед следующим вопросом.")
        return

    await bot.send_chat_action(message.chat.id, "typing")

    answer = await _generate_reply(http_session, character, [], user_text)

    key = _memory_key(message.chat.id, message.from_user.id)
    entry = {
        "character": character_key,
        "turns": 1,
        "history": [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": answer},
        ],
        "bot_message_ids": [],
    }
    await _send_ai_reply(message, answer, key, entry)


@ai_router.message(F.reply_to_message, F.text)
async def continue_ai_dialog_handler(message: Message, http_session: aiohttp.ClientSession, bot: Bot):
    if re.match(r"^!(ии|персонажи|забыть)\b", message.text, flags=re.IGNORECASE):
        return

    replied = message.reply_to_message
    if not replied or not replied.from_user or replied.from_user.id != bot.id:
        return

    memory = await load_memory()
    key = _memory_key(message.chat.id, message.from_user.id)
    entry = memory.get(key)
    if not entry:
        return

    tracked_ids = entry.get("bot_message_ids") or []
    if tracked_ids and replied.message_id not in tracked_ids:
        return

    characters = await load_characters()
    character = characters.get(entry["character"])
    if not character:
        return

    wait = await _check_user_cooldown(message.from_user.id)
    if wait is not None:
        await reply_in_topic(message, f"⏳ Подожди {wait} сек. перед следующим вопросом.")
        return

    await bot.send_chat_action(message.chat.id, "typing")

    history = entry.get("history", [])
    user_text = message.text.strip()

    answer = await _generate_reply(
        http_session, character, history, user_text,
        turns=entry.get("turns", 0),
    )

    max_history = int(character.get("max_history") or AI_MAX_HISTORY_MESSAGES)
    history.append({"role": "user", "content": user_text})
    history.append({"role": "assistant", "content": answer})
    entry["history"] = history[-max_history * 2:]
    entry["turns"] = entry.get("turns", 0) + 1

    await _send_ai_reply(message, answer, key, entry)
