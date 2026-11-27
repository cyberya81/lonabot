"""
Конфигурация бота LonaRPG Community
"""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Токен бота и ключ LLM — только из окружения / .env
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# Сначала LLM_* (OpenRouter / Together / Cerebras), иначе старые GROQ_*
LLM_API_KEY = (
    os.getenv("LLM_API_KEY", "").strip()
    or os.getenv("GROQ_API_KEY", "").strip()
)
LLM_API_URL = (
    os.getenv("LLM_API_URL", "").strip()
    or os.getenv("GROQ_API_URL", "").strip()
    or "https://api.groq.com/openai/v1/chat/completions"
)
LLM_MODEL = (
    os.getenv("LLM_MODEL", "").strip()
    or os.getenv("GROQ_MODEL", "").strip()
    or "openai/gpt-oss-20b"
)

# Совместимость со старым кодом
GROQ_API_KEY = LLM_API_KEY
GROQ_API_URL = LLM_API_URL
GROQ_MODEL = LLM_MODEL

# Пути к JSON файлам данных
DATA_DIR = Path("data")
BANS_FILE = DATA_DIR / "bans.json"
MUTES_FILE = DATA_DIR / "mutes.json"
WELCOME_FILE = DATA_DIR / "welcome.json"
RULES_FILE = DATA_DIR / "rules.json"
UPDATES_FILE = DATA_DIR / "updates.json"
MAPS_FILE = DATA_DIR / "maps.json"
CHANNEL_STATE_FILE = DATA_DIR / "channel.json"
AI_CHARACTERS_FILE = DATA_DIR / "characters.json"
AI_MEMORY_FILE = DATA_DIR / "ai_memory.json"

# Настройки парсера обновлений
UPDATES_CHECK_INTERVAL = 1200  # 20 минут в секундах
UPDATES_CHAT_ID = -1003790930801
UPDATES_THREAD_ID = 53

CHANNEL_USERNAME = "@abvgd12345ad"
# Поддерживаем как теги, привязанные к каналу, так и обычный #news.
CHANNEL_HASHTAGS = ["#fanart@lonarpg", "#news@lonarpg", "#news"]
CHANNEL_TARGET_CHAT_ID = -1003790930801
CHANNEL_TARGET_THREAD_ID = 11230

# URL для парсинга
UPDATES_URL = "https://lonarpg.online/Download/"
VERSION_JSON_URL = "https://lonarpg.online/version.json"
ONLINE_API_URL = "http://lonarpg.online:50123/api/worldmap/online_players"
LAUNCHER_URL = "https://lonarpg.online/Download/Installer.exe"
NEWS_JSON_URL = "https://lonarpg.online/Launcher/news.json"

# URL-ы статуса игровых серверов (команда "статус")
SERVER_STATUS_URLS = {
    "anarchy": "http://lonarpg.online:50123/status",
    "pvp": "http://lonarpg.online:50124/status",
    "vip": "http://lonarpg.online:50125/status",
}
SERVER_DISPLAY_NAMES = {
    "anarchy": "Анархия",
    "pvp": "Pvp Арена",
    "vip": "VIP",
}
STATUS_REQUEST_TIMEOUT = 5

# ID администраторов по умолчанию
DEFAULT_ADMINS = [7209807539, 8560098255]

# Команда «онлайн» обновляется достаточно часто, но общий короткий кэш
# защищает API от нескольких одинаковых команд, отправленных одновременно.
ONLINE_CACHE_TTL = 5
MAPS_CACHE_TTL = 3600

AI_GLOBAL_COOLDOWN = 5
AI_MAX_HISTORY_MESSAGES = 12
AI_MAX_TOKENS = 500
AI_TEMPERATURE = 0.75
AI_REQUEST_TIMEOUT = 30
AI_REMINDER_INTERVAL = 3

DEFAULT_WELCOME_TEXT = """👋 Приветик, <a href='tg://user?id={user_id}'>{user_name}</a>! 

Ты попал в место, где делают <b>онлайн версию LonaRPG</b>.

Тут можно найти друзей для приключений, <a href='https://t.me/lonaonline/11/12'>открыть свою гильдию</a> или <a href='https://t.me/lonaonline/5550/5553'>рассказать о багах</a>.

Уверуй в Святого, прочитай <a href='https://t.me/lonaonline/2/87'>правила</a> и тогда мы станем хорошими друзьями!"""

DEFAULT_WELCOME_PHOTO = "https://i.postimg.cc/zGMz6s82/1774806899041-019d3abb-d708-70dc-8cbc-390f3499de44.png"

DEFAULT_RULES = """📌 <b>Правила чата:</b>
<b>☠️ Что я не люблю:</b>
1. <b>Флуд и спам</b> — раздражает
2. <b>Контент 18+</b> — фу, бяка
3. <b>Политика и дискриминация</b> — это нравится зеленокожим
4. <b>Токсичность и оскорбления</b> — нельзя!

<b>📌Общее:</b>
• Админы главнее меня — слушайся их
• Правила одинаковые для всех
• Что творил вне чата — мне не интересно
• Не нравятся правила? Дверь открыта"""

MESSAGES = {
    "no_admin_rights": "❌ Это не для тебя.",
    "bot_no_ban_rights": "❌ Я не могу выгонять, у меня лапки!",
    "bot_no_mute_rights": "❌ Я не могу затыкать, у меня лапки!",

    "ban_success": "☠️ <a href='tg://user?id={user_id}'>{user_name}</a> стал хорошим другом Коконы!",
    "ban_user_not_found": "❌ Не нашла. Может, уже ушёл сам?",
    "ban_cannot_ban_admin": "❌ Это выше моих сил.",
    "ban_no_target": "❌ Кого выгонять? Я не умею читать мысли.",
    "ban_list_empty": "📋 Список хороших друзей пуст.",
    "ban_list_header": "📋 <b>Список хороших друзей:</b>\n\n",

    "mute_success": "🔇 <a href='tg://user?id={user_id}'>{user_name}</a> замолчал на {duration}.",
    "mute_user_not_found": "❌ Не нашла. Может, его тут нет?",
    "mute_cannot_mute_admin": "❌ Это выше моих сил.",
    "mute_no_target": "❌ Кого заткнуть? Укажи.",
    "mute_no_duration": "❌ Укажи время. Пример: мут (ответом) 30 минут",
    "mute_invalid_duration": "❌ Неверный формат времени. Пример: 30 минут, 2 часа, 1 день",
    "mute_min_duration": "❌ Меньше минуты? Это несерьёзно.",
    "mute_list_empty": "📋 Список молчунов пуст.",
    "mute_list_header": "📋 <b>Кто сейчас молчит:</b>\n\n",
    "unmute_success": "🔊 <a href='tg://user?id={user_id}'>{user_name}</a> снова говорит.",
    "unmute_no_target": "❌ Кому говорить? Укажи.",

    "welcome_text_updated": "✅ Текст приветствия обновлён.",
    "welcome_photo_updated": "✅ Фото приветствия обновлено.",
    "welcome_photo_invalid": "❌ Неверная ссылка на изображение. Ссылка должна заканчиваться на .png, .jpg или .jpeg",
    "welcome_no_text": "❌ Укажите текст приветствия.",
    "welcome_no_photo": "❌ Укажите ссылку на изображение.",

    "unban_success": "✅ <a href='tg://user?id={user_id}'>{user_name}</a> освобождён из темницы Ноэртауна.",
    "unban_no_target": "❌ Кого воскресить? Укажи.",
    "unban_not_banned": "❌ Он ещё жив. Пока что.",

    "rules_updated": "✅ Правила чата обновлены.",
    "rules_no_text": "❌ Укажите текст правил.",

    "only_group": "❌ Я работаю только в таверне.",
}
