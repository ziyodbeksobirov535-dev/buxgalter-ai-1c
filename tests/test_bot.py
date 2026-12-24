"""Bot boshidan oxirigacha: soxta Telegram orqali haqiqiy Dispatcher'ga xabar beriladi (tarmoqqa chiqilmaydi)."""
import asyncio
import io
from datetime import datetime, timezone

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendDocument, SendMessage
from aiogram.types import Chat, Message, Update
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import bot
import config
import core
import db
import main
import services_business as business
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
            return Message(message_id=len(self.sent), date=datetime.now(timezone.utc), chat=Chat(id=method.chat_id, type="private"),
                           text=method.text).as_(bot_)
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


# ---------------------------------------------------------------- hisobotlar 4010 / 6010 / 4310 / 6310
ORG = "11111111-1111-1111-1111-111111111111"
KEYS = {"40.10": "22222222-0000-0000-0000-000000000040", "60.10": "22222222-0000-0000-0000-000000000060",
        "43.10": "22222222-0000-0000-0000-000000000043", "63.10": "22222222-0000-0000-0000-000000000063"}


class OneC:
    """Sun'iy jonli 1C: faqat GET, schyot filtrini serverdagidek qo'llaydi."""
    mode = "live"

    def __init__(self):
        self.t, self.calls = self, []
        self.balances = [("40.10", f"m{i}", 1000.0 + i) for i in range(12)] + [("40.10", "m0", 500.0), ("40.10", "m1", -70.0),
                         ("60.10", "y1", -900.0), ("60.10", "y2", 40.0), ("60.10", None, -10.0)]

    async def _metadata(self):
        return {"sets": set()}

    async def organization(self):
        return {"Ref_Key": ORG, "ИНН": "000000000"}

    async def query(self, entity, conds, **kw):
        assert entity == business.E_ACCOUNTS
        return [{"Ref_Key": k, "Code": c} for c, k in KEYS.items()] + [{"Ref_Key": "x", "Code": "40.20"}]

    async def get(self, entity, key):
        return {"Ref_Key": key, "Description": "=Sinov <" + key + ">", "ИНН": "000000001"}

    async def _request(self, method, path):
        self.calls.append((method, path))
        assert method == "GET" and "/Balance(" in path and ORG in path
        out = []
        for code, cp, v in self.balances:
            if KEYS[code] in path:
                out.append({"Организация_Key": ORG, "Account_Key": KEYS[code], "СуммаBalance": v,
                            **({"ExtDimension1": cp, "ExtDimension1_Type": "StandardODATA." + business.E_COUNTERPARTY} if cp else {})})
        return {"value": out}


@pytest.fixture
def onec(linked, monkeypatch):
    db.update_firm(DEMO_FIRM, {"inn": "000000000"})
    business.REFS.clear(), business.LOCKS.clear(), bot._reports.clear()
    o = OneC()
    monkeypatch.setattr(core, "get_onec", lambda _f: o)
    return o


def texts(out):
    return [m.text for m in out if isinstance(m, (SendMessage, EditMessageText))]


def test_debtors_report_pages_and_totals(tg, onec):
    assert [b.callback_data for b in buttons(tg(bot.B_REPORTS)[0])][:4] == [f"acc:1:{c}:0" for c in ("4010", "6010", "4310", "6310")]
    out = tg("4010")
    text = texts(out)[-1]
    assert "4010 — Mijozlarning bizga qarzi" in text and "12 ta kontragent" in text and "Sinov &lt;m0&gt;" in text
    assert bot.money(sum(1000 + i for i in range(12)) + 500) in text  # bir kontragentning ikki shartnomasi qo'shildi
    assert "ortiqcha to‘lagan: 70 so'm" in text and text.index("m0") < text.index("m11")  # eng kattasi birinchi
    more = buttons(out[-1])[0]
    reads = len(onec.calls)
    page2 = texts(tg.press(more.callback_data))[-1]
    assert "11. " in page2 and "12. " in page2 and "13. " not in page2 and len(onec.calls) == reads  # xuddi o'sha natijadan


def test_payables_use_credit_side_and_keep_rows_without_counterparty(tg, onec):
    text = texts(tg("60.10"))[-1]
    assert "Jami: <b>910 so'm</b> (2 ta kontragent)" in text and "Kontragent ko‘rsatilmagan" in text
    assert "ortiqcha to‘laganmiz: 40 so'm" in text


def test_summary_reads_each_account_once(tg, onec):
    text = texts(tg.press("accs:1"))[-1]
    assert all(c in text for c in ("(4010)", "(6010)", "(4310)", "(6310)")) and len(onec.calls) == 4


def test_excel_has_everything_and_names_are_not_formulas(tg, onec):
    doc = [m for m in tg.press("accx:1:4010") if isinstance(m, SendDocument)][0]
    ws = load_workbook(io.BytesIO(doc.document.data)).active
    cells = [[c.value for c in r] for r in ws.iter_rows()]
    assert doc.document.filename.startswith("4010_") and sum(1 for r in cells if str(r[1]).startswith("=Sinov")) == 13
    assert [r[3] for r in cells if r[1] == "Jami"] == [sum(1000 + i for i in range(12)) + 500, 70]
    assert all(c.data_type != "f" for r in ws.iter_rows() for c in r)


def test_report_never_mixes_firms_or_organizations(tg, onec, linked):
    out = tg.press("acc:999:4010:0")
    assert len(out) == 1 and out[0].show_alert and not onec.calls
    db.update_firm(DEMO_FIRM, {"inn": "999999999"})
    assert "STIRi tasdiqlanmadi" in texts(tg("4010"))[-1] and not onec.calls


def test_report_error_is_plain_and_hides_connection(tg, onec, monkeypatch):
    async def fail(*a):
        raise business.ODataError("MAXFIY-URL")
    monkeypatch.setattr(onec, "_request", fail, raising=False)
    text = texts(tg("6310"))[-1]
    assert "1C ma’lumoti olinmadi" in text and "MAXFIY" not in text


def test_stranger_cannot_open_reports(tg):
    assert "Kod olish" in tg("4010")[0].text
    assert tg.press("acc:1:4010:0")[0].show_alert and tg.press("accx:1:4010")[0].show_alert
