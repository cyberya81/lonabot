"""
LonaRPG Community Bot
"""
import asyncio
import logging
import sys
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.types import Message as TgMessage
from ai import ai_router
from config import BOT_TOKEN, CHANNEL_USERNAME, LLM_API_KEY, LLM_MODEL
from handlers import router, private_router
from parse import parse_router, UpdateChecker
from tg import tg_router, ChannelWatcher
from utils import init_data_files, MuteScheduler
from middlewares import RateLimitMiddleware

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        RotatingFileHandler(
            "bot.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8"
        )
    ]
)
logging.getLogger("aiogram.event").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


@dataclass
class AppContext:
    bot: Bot
    mute_scheduler: MuteScheduler
    update_checker: UpdateChecker
    rate_limiter: RateLimitMiddleware
    http_session: aiohttp.ClientSession
    channel_watcher: ChannelWatcher


async def on_startup(ctx: AppContext):
    logger.info("Инициализация файлов данных...")
    init_data_files()

    logger.info("Запуск планировщика размутов...")
    await ctx.mute_scheduler.start()

    logger.info("Запуск планировщика обновлений...")
    await ctx.update_checker.start()

    logger.info("Запуск фоновой очистки rate limiter...")
    ctx.rate_limiter.start()

    bot_info = await ctx.bot.get_me()
    try:
        membership = await ctx.bot.get_chat_member(CHANNEL_USERNAME, bot_info.id)
        if membership.status not in {
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
        }:
            logger.error(
                "Бот не является администратором канала %s и не будет получать channel_post. "
                "Добавьте @%s в администраторы канала.",
                CHANNEL_USERNAME, bot_info.username,
            )
        else:
            logger.info("Проверка канала %s: бот является администратором", CHANNEL_USERNAME)
    except Exception as e:
        logger.error(
            "Не удалось проверить доступ к каналу %s: %s. "
            "Для получения channel_post добавьте @%s в администраторы канала.",
            CHANNEL_USERNAME, e, bot_info.username,
        )

    logger.info("Бот @%s успешно запущен!", bot_info.username)


async def on_shutdown(ctx: AppContext):
    logger.info("Остановка планировщика размутов...")
    await ctx.mute_scheduler.stop()

    logger.info("Остановка планировщика обновлений...")
    await ctx.update_checker.stop()

    logger.info("Остановка фоновой очистки rate limiter...")
    await ctx.rate_limiter.stop()

    logger.info("Остановка пересылки канала...")
    await ctx.channel_watcher.stop()

    logger.info("Закрытие общей HTTP-сессии...")
    if not ctx.http_session.closed:
        await ctx.http_session.close()

    logger.info("Бот остановлен.")


async def main():
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        logger.error("Токен бота не установлен! Задайте BOT_TOKEN в .env")
        sys.exit(1)

    if not LLM_API_KEY:
        logger.warning("LLM_API_KEY не задан — модуль !ии работать не будет")
    else:
        logger.info("Нейросеть: %s", LLM_MODEL)

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )

    dp = Dispatcher()

    rate_limiter = RateLimitMiddleware(rate_limit=2.0)
    dp.message.middleware(rate_limiter)

    http_session = aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=10, connect=5)
    )

    channel_watcher = ChannelWatcher(bot)

    ctx = AppContext(
        bot=bot,
        mute_scheduler=MuteScheduler(bot),
        update_checker=UpdateChecker(bot, http_session),
        rate_limiter=rate_limiter,
        http_session=http_session,
        channel_watcher=channel_watcher,
    )

    dp["update_checker"] = ctx.update_checker
    dp["mute_scheduler"] = ctx.mute_scheduler
    dp["http_session"] = ctx.http_session
    dp["rate_limiter"] = ctx.rate_limiter

    @dp.channel_post()
    async def on_channel_post(message: TgMessage):
        expected_username = CHANNEL_USERNAME.lstrip("@").casefold()
        actual_username = (message.chat.username or "").casefold()
        logger.info(
            "Получен channel_post: chat_id=%s, username=@%s, message_id=%s",
            message.chat.id, message.chat.username or "—", message.message_id,
        )
        if actual_username != expected_username:
            logger.info(
                "Пропуск channel_post %s: канал @%s не совпадает с @%s",
                message.message_id, message.chat.username or "—", CHANNEL_USERNAME,
            )
            return
        await ctx.channel_watcher.handle_post(message)

    dp.include_router(private_router)
    dp.include_router(parse_router)
    dp.include_router(tg_router)
    dp.include_router(router)
    dp.include_router(ai_router)

    async def _startup(): await on_startup(ctx)
    async def _shutdown(): await on_shutdown(ctx)

    dp.startup.register(_startup)
    dp.shutdown.register(_shutdown)

    try:
        logger.info("Запуск бота")
        # Не сбрасываем накопившиеся channel_post при перезапуске: polling
        # должен обработать сообщения, которые Telegram ещё хранит в очереди.
        await bot.delete_webhook(drop_pending_updates=False)
        allowed = dp.resolve_used_update_types()
        if "channel_post" not in allowed:
            allowed.append("channel_post")
        await dp.start_polling(bot, allowed_updates=allowed)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен")
    except Exception as e:
        logger.exception("Критическая ошибка: %s", e)
        sys.exit(1)
