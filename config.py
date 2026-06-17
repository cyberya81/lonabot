"""
Конфигурация бота LonaRPG Community
"""
import os
from pathlib import Path
from typing import List

# Токен бота
BOT_TOKEN = os.getenv("BOT_TOKEN", "8735150280:AAHMnQETt-n6Kn_ZnIGemRiLMQCTmsCKy0k")

# Пути к JSON файлам данных
DATA_DIR = Path("data")
BANS_FILE = DATA_DIR / "bans.json"
MUTES_FILE = DATA_DIR / "mutes.json"
WELCOME_FILE = DATA_DIR / "welcome.json"
RULES_FILE = DATA_DIR / "rules.json"
UPDATES_FILE = DATA_DIR / "updates.json"
MAPS_FILE = DATA_DIR / "maps.json"
CHANNEL_STATE_FILE = DATA_DIR / "channel.json"

# Настройки парсера обновлений
UPDATES_CHECK_INTERVAL = 1200  # 20 минут в секундах
UPDATES_CHAT_ID = -1003790930801
UPDATES_THREAD_ID = 53

CHANNEL_USERNAME = "@abvgd12345ad"
CHANNEL_HASHTAGS = ["#fanart@lonarpg", "#news@lonarpg"]        # свои хэштеги
CHANNEL_TARGET_CHAT_ID = -1003790930801       # ID целевого чата
CHANNEL_TARGET_THREAD_ID = 11230           # ID темы в чате
CHANNEL_CHECK_INTERVAL = 1800                # секунды, не используется при polling

# URL для парсинга
UPDATES_URL = "https://lonarpg.online/Download/"
VERSION_JSON_URL = "https://lonarpg.online/version.json"
ONLINE_API_URL = "http://lonarpg.online:50123/api/worldmap/online_players"
LAUNCHER_URL = "https://lonarpg.online/Download/Installer.exe"

# ID администраторов по умолчанию
DEFAULT_ADMINS = [7209807539, 8560098255]

MAX_LIST_ITEMS = 3          # Максимум пунктов ul при парсинге патча
ONLINE_CACHE_TTL = 20       # Секунды
MAPS_CACHE_TTL = 3600       # 1 час

# Приветствие по умолчанию
DEFAULT_WELCOME_TEXT = """👋 Приветик, <a href='tg://user?id={user_id}'>{user_name}</a>! 

Ты попал в место, где делают <b>онлайн версию LonaRPG</b>.

Тут можно <a href='https://t.me/lonaonline/9/10'>найти друзей</a> для приключений, <a href='https://t.me/lonaonline/11/12'>открыть свою гильдию</a> или <a href='https://t.me/lonaonline/7/8'>рассказать о багах</a>.

Уверуй в Святого, прочитай <a href='https://t.me/lonaonline/2/87'>правила</a> и тогда мы станем хорошими друзьями!"""

DEFAULT_WELCOME_PHOTO = "https://i.postimg.cc/zGMz6s82/1774806899041-019d3abb-d708-70dc-8cbc-390f3499de44.png"

# Правила по умолчанию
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

# Сообщения бота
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
    "mute_no_duration": "❌ Укажи время. Пример: мут @user 30 минут",
    "mute_invalid_duration": "❌ Неверный формат времени. Пример: 30 минут, 2 часа",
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