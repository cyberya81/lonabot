"""
Middleware для бота
"""
import re
import time
import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from aiogram import BaseMiddleware
from aiogram.types import Message

from config import DEFAULT_ADMINS

logger = logging.getLogger(__name__)

_COMMAND_RE = re.compile(r"^[!+\-/]|^(?:бан|кик|мут|мьют|размут|анмут|разбан|анбан|правила|баны|муты|онлайн|статус|команды|help|хелп|канал|обновы)\b", re.IGNORECASE)


class RateLimitMiddleware(BaseMiddleware):
    STALE_THRESHOLD = 300
    CLEANUP_INTERVAL = 300

    def __init__(self, rate_limit: float = 2.0):
        self.rate_limit = rate_limit
        self._last_message: Dict[Tuple[int, int], float] = {}
        self._cleanup_task: Optional[asyncio.Task] = None

    def start(self):
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            logger.debug("RateLimitMiddleware: фоновая очистка запущена")

    async def stop(self):
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            logger.debug("RateLimitMiddleware: фоновая очистка остановлена")

    async def _cleanup_loop(self):
        while True:
            await asyncio.sleep(self.CLEANUP_INTERVAL)
            self._cleanup_stale()

    def _cleanup_stale(self):
        now = time.monotonic()
        stale = [
            key for key, ts in self._last_message.items()
            if now - ts > self.STALE_THRESHOLD
        ]
        for key in stale:
            del self._last_message[key]

        if stale:
            logger.debug(
                "RateLimitMiddleware: очищено %d устаревших записей, осталось %d",
                len(stale),
                len(self._last_message)
            )

    async def __call__(
        self,
        handler: Callable[[Message, Dict[str, Any]], Awaitable[Any]],
        event: Message,
        data: Dict[str, Any]
    ) -> Any:
        user = event.from_user
        if user is None:
            return await handler(event, data)

        if user.id in DEFAULT_ADMINS:
            return await handler(event, data)

        text = (event.text or "").strip()
        if text and _COMMAND_RE.search(text):
            return await handler(event, data)

        key = (event.chat.id, user.id)
        now = time.monotonic()
        last = self._last_message.get(key, 0.0)

        if now - last < self.rate_limit:
            logger.debug(
                "Rate limit: chat=%s user_id=%s, delta=%.2fs < %.2fs",
                event.chat.id, user.id, now - last, self.rate_limit
            )
            return

        self._last_message[key] = now
        return await handler(event, data)
