"""Bot boshidan oxirigacha: soxta Telegram orqali haqiqiy Dispatcher'ga xabar beriladi (tarmoqqa chiqilmaydi)."""
import asyncio
from datetime import datetime, timezone

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import Chat, Message, Update
from fastapi.testclient import TestClient

import bot
import config
import core
import db
import main
import services_ehf
from tests.conftest import DEMO_FIRM

TG = 5551
DP = bot.make_dispatcher()  # router faqat bitta dispatcher'ga ulanadi


class FakeTelegram(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def make_request(self, bot_, method, timeout=None):
        self.sent.append(method)
        if isinstance(method, SendMessage):
            return Message(message_id=len(self.sent), date=datetime.now(timezone.utc), chat=Chat(id=method.chat_id, type="private"), text=method.text)
        return True

    async def stream_content(self, *a, **k):
        yield b""

    async def close(self):
        pass


@pytest.fixture
def tg():
    session = FakeTelegram()
    b = Bot("12345:" + "x" * 35, session=session, default=DefaultBotProperties(parse_mode="HTML"))
    user = {"id": TG, "is_bot": False, "first_name": "Sinov"}

    def feed(**upd):
        before = len(session.sent)
        asyncio.run(DP.feed_update(b, Update.model_validate({"update_id": 1, **upd})))
        return session.sent[before:]

    def msg(chat="private", **body):
        return {"message_id": 1, "date": 1, "chat": {"id": TG, "type": chat}, "from": user, **body}

    def write(text, chat="private"):
        ents = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text.startswith("/") else None
        return feed(message=msg(chat, text=text, **({"entities": ents} if ents else {})))

    def press(data, chat="private"):
        return feed(callback_query={"id": "1", "from": user, "chat_instance": "1", "data": data, "message": msg(chat, text="x")})

    write.press, write.feed, write.msg = press, feed, msg
    return write


@pytest.fixture
def linked():
    user = db.create_user("buh", "sinov-12345", "accountant", firm_ids=[DEMO_FIRM])
    db.consume_link_code(db.create_link_code(user["id"]), TG)
    return user


@pytest.fixture
def tasks(linked, monkeypatch):
    """12 ta kiritilmagan faktura."""
    s = core.get_session(core.session_id(linked["id"], DEMO_FIRM), DEMO_FIRM)
    s.didox = [{"id": f"r{i}", "number": f"N-{i}", "date": "2026-05-20", "counterparty_name": "Sinov <MChJ>", "amount": 1000.0 + i,
                "status": "new", "posted": False} for i in range(12)]
    s.analyzed_with = {"didox_loaded_at": datetime.now(timezone.utc).isoformat()}
    monkeypatch.setattr(services_ehf, "issue_of", lambda r: "missing_in")
    monkeypatch.setattr(core, "snapshot", lambda *a, **k: {"outdated": False, "stale": False})

    async def never(*a, **k):
        raise AssertionError("bot E-DOCS ga murojaat qilmasligi kerak")
    monkeypatch.setattr(core, "load_didox", never)
    return s


def buttons(m):
    return [b for row in m.reply_markup.inline_keyboard for b in row]


def test_stranger_sees_only_how_to_link(tg):
    for text in ("/start", "/bugun", bot.B_TODAY, bot.B_FIRM, "qarzlar qancha?"):
        out = [m for m in tg(text) if isinstance(m, SendMessage)]
        assert len(out) == 1 and "Kod olish" in out[0].text and out[0].reply_markup is None


def test_link_opens_with_one_tap_and_code_works_once(tg):
    user = db.create_user("buh", "sinov-12345", "accountant", firm_ids=[DEMO_FIRM])
    code = db.create_link_code(user["id"])
    out = tg(f"/start {code}")
    assert "Bog'landi" in out[0].text and out[1].reply_markup == bot.MENU
    assert db.get_user_by_telegram(TG)["id"] == user["id"]
    db.unlink_telegram(user["id"])
    assert "eskirgan" in tg(code)[0].text


def test_menu_buttons_answer_simply(tg, linked):
    assert tg("/start")[0].reply_markup == bot.MENU
    assert "Excel" in tg(bot.B_BANK)[0].text
    assert "Savolingizni" in tg(bot.B_ASK)[0].text
    assert buttons(tg(bot.B_FIRM)[0])[0].callback_data == f"firm:{DEMO_FIRM}"
    assert "Rasm" in tg.feed(message=tg.msg(sticker={"file_id": "a", "file_unique_id": "a", "type": "regular", "width": 1,
                                                     "height": 1, "is_animated": False, "is_video": False}))[0].text


def test_today_opens_exact_rows_page_by_page_without_edocs(tg, tasks):
    today = tg(bot.B_TODAY)[0]
    assert "12 ta kirim faktura 1C ga kiritilmagan" in today.text
    first = [m for m in tg.press(buttons(today)[0].callback_data) if isinstance(m, SendMessage)][0]
    assert first.text.count("•") == 10 and "№N-0, 20.05.2026" in first.text and "Sinov &lt;MChJ&gt;" in first.text
    more = buttons(first)[0]
    assert more.text == "Yana 2 ta (2 ta qoldi)"
    second = [m for m in tg.press(more.callback_data) if isinstance(m, SendMessage)][0]
    assert second.text.count("•") == 2 and second.reply_markup is None


def test_old_or_foreign_list_button_shows_nothing(tg, tasks):
    for data in (f"task:{DEMO_FIRM}:missing_in:500", f"task:{DEMO_FIRM}:amount:0", "task:999:missing_in:0"):
        out = tg.press(data)
        assert len(out) == 1 and isinstance(out[0], AnswerCallbackQuery) and out[0].show_alert


def test_bot_is_silent_in_groups(tg, tasks):
    assert tg("/bugun", chat="group") == [] and tg(bot.B_TODAY, chat="supergroup") == []
    assert tg.press(f"task:{DEMO_FIRM}:missing_in:0", chat="group") == []


def test_crash_gives_plain_message_without_details(tg, linked, monkeypatch, caplog):
    async def boom(*a, **k):
        raise RuntimeError("maxfiy-tafsilot")
    monkeypatch.setattr(bot.services_ai, "chat", boom)
    out = [m for m in tg("savol") if isinstance(m, SendMessage)]
    assert len(out) == 1 and "Kutilmagan xato" in out[0].text and "maxfiy" not in out[0].text
    assert "maxfiy" not in "".join(r.getMessage() for r in caplog.records if r.name == "buxgalter.bot")


def test_web_gives_ready_link(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "12345:x")
    monkeypatch.setattr(bot, "USERNAME", "sinov_bot")
    monkeypatch.setattr(bot, "run_polling", lambda: asyncio.sleep(0))
    db.create_user("ega", "sinov-12345", "owner")
    with TestClient(main.app, base_url="http://127.0.0.1") as c:
        c.post("/api/auth/login", json={"username": "ega", "password": "sinov-12345"})
        r = c.post("/api/auth/telegram-code").json()
    assert r["link"] == f"https://t.me/sinov_bot?start={r['code']}"
