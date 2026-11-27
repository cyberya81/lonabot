import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

# В рабочем окружении зависимости ставятся из requirements.txt. Этот stub
# позволяет запускать чисто локальные тесты даже в неполном виртуальном окружении.
if "dotenv" not in sys.modules:
    dotenv = types.ModuleType("dotenv")
    dotenv.load_dotenv = lambda: False
    sys.modules["dotenv"] = dotenv

from parse import UpdateChecker
from tg import ChannelWatcher, has_required_hashtag


class UpdateMarkdownTests(unittest.TestCase):
    def setUp(self):
        self.checker = UpdateChecker(None, None)

    def test_limited_markdown_becomes_safe_telegram_html(self):
        result = self.checker._format_news_text(
            "### Заголовок\n\n- **Важно**: <текст> & данные\n- второй пункт"
        )

        self.assertIn("<b>Заголовок</b>", result)
        self.assertIn("• <b>Важно</b>: &lt;текст&gt; &amp; данные", result)
        self.assertIn("• второй пункт", result)
        self.assertNotIn("###", result)

    def test_truncation_closes_generated_html_tags(self):
        content = "<b>" + "x" * 5000 + "</b>"
        footer = "\n\n🔗 <a href='https://example.test'>Подробнее на сайте</a>"

        result = self.checker._build_notification_text("1", content, footer)

        self.assertIn("</b>\n<i>…</i>", result)
        self.assertTrue(result.endswith(footer))


class ChannelForwardingTests(unittest.IsolatedAsyncioTestCase):
    def test_news_hashtag_variants_are_accepted(self):
        self.assertTrue(has_required_hashtag("Новость #news"))
        self.assertTrue(has_required_hashtag("Новость #news@lonarpg"))
        self.assertTrue(has_required_hashtag("Арт #fanart@lonarpg"))
        self.assertFalse(has_required_hashtag("Новость без метки"))

    async def test_post_is_marked_only_after_successful_send(self):
        watcher = ChannelWatcher(AsyncMock())
        saved = AsyncMock()

        with patch("tg.save_last_post_id", saved), patch(
            "tg.send_post", new=AsyncMock(side_effect=RuntimeError("temporary failure"))
        ):
            await watcher._publish(80, None, "текст", None)
        saved.assert_not_awaited()

        with patch("tg.save_last_post_id", saved), patch(
            "tg.send_post", new=AsyncMock()
        ):
            await watcher._publish(80, None, "текст", None)
        saved.assert_awaited_once_with(80)

    async def test_single_photo_post_is_forwarded(self):
        watcher = ChannelWatcher(AsyncMock())
        message = SimpleNamespace(
            message_id=80,
            text=None,
            caption="Новость #news",
            entities=[],
            caption_entities=[],
            photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id="large")],
            media_group_id=None,
        )

        with patch("tg.get_channel_settings", new=AsyncMock(return_value={"enabled": True, "last_post_id": 79})), patch.object(
            watcher, "_publish", new=AsyncMock()
        ) as publish:
            await watcher.handle_post(message)

        publish.assert_awaited_once()
        self.assertEqual(publish.await_args.args[0], 80)
        self.assertEqual(publish.await_args.args[1], ["large"])

