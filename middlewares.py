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

# Как долго хранить запись после последнего сообщения пользователя.
# Записи старше этого порога удаляются фоновой задачей.
_STALE_THRESHOLD = 300  # 5 минут

# Как часто запускать очистку словаря.
_CLEANUP_INTERVAL = 300  # 5 минут


class RateLimitMiddleware(BaseMiddleware):
    def __init__(self, rate_limit: float = 2.0):
        """
        :param rate_limit: минимальный интервал между сообщениями в секундах
        """
        self.rate_limit = rate_limit
        # {user_id: last_message_timestamp}
        # asyncio однопоточен, поэтому отдельный lock не нужен:
        # между строками без await гонок быть не может.
        self._last_message: Dict[int, float] = {}
        self._cleanup_task: Optional[asyncio.Task] = None

    def start(self):
        """
        Запускает фоновую задачу очистки.
        Вызывать после того, как event loop уже запущен —
        например, из on_startup в main.py.
        """
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            logger.debug("RateLimitMiddleware: фоновая очистка запущена")

    async def stop(self):
        """
        Останавливает фоновую задачу очистки.
        Вызывать из on_shutdown в main.py.
        """
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            logger.debug("RateLimitMiddleware: фоновая очистка остановлена")

    async def _cleanup_loop(self):
        """Периодически удаляет устаревшие записи из словаря."""
        while True:
            await asyncio.sleep(_CLEANUP_INTERVAL)
            self._cleanup_stale()

    def _cleanup_stale(self):
        """
        Удаляет записи пользователей, которые не писали дольше _STALE_THRESHOLD.
        Вызывается только из фоновой задачи — горячий путь обработки
        сообщений остаётся O(1).
        """
        now = time.monotonic()
        stale_users = [
            uid for uid, ts in self._last_message.items()
            if now - ts > _STALE_THRESHOLD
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

        # Горячий путь: только чтение и запись в словарь — O(1).
        # Никакой итерации по всему словарю здесь нет.
        last = self._last_message.get(user_id, 0.0)

        if now - last < self.rate_limit:
            logger.debug(
                "Rate limit: user_id=%s, delta=%.2fs < %.2fs",
                user_id, now - last, self.rate_limit
            )
            return  # молча игнорируем

        self._last_message[user_id] = now

        return await handler(event, data)