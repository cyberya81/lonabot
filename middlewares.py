"""
Middleware для бота
"""
import time
import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from aiogram import BaseMiddleware
from aiogram.types import Message

logger = logging.getLogger(__name__)


class RateLimitMiddleware(BaseMiddleware):
    STALE_THRESHOLD = 300
    CLEANUP_INTERVAL = 300

    def __init__(self, rate_limit: float = 2.0):
        """
        :param rate_limit: минимальный интервал между сообщениями в секундах
        """
        self.rate_limit = rate_limit
        self._last_message: Dict[int, float] = {}
        self._cleanup_task: Optional[asyncio.Task] = None

    def start(self):
        """Запускает фоновую задачу очистки."""
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            logger.debug("RateLimitMiddleware: фоновая очистка запущена")

    async def stop(self):
        """Останавливает фоновую задачу очистки."""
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
        """Удаляет записи пользователей, которые не писали дольше STALE_THRESHOLD."""
        now = time.monotonic()
        stale_users = [
            uid for uid, ts in self._last_message.items()
            if now - ts > self.STALE_THRESHOLD
        ]
        for uid in stale_users:
            del self._last_message[uid]

        if stale_users:
            logger.debug(
                "RateLimitMiddleware: очищено %d устаревших записей, осталось %d",
                len(stale_users),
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

        user_id = user.id
        now = time.monotonic()
        last = self._last_message.get(user_id, 0.0)

        if now - last < self.rate_limit:
            logger.debug(
                "Rate limit: user_id=%s, delta=%.2fs < %.2fs",
                user_id, now - last, self.rate_limit
            )
            return

        self._last_message[user_id] = now
        return await handler(event, data)