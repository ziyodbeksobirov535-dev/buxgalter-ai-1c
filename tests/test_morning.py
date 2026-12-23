"""🌅 Ertalabki yangilash: bir marta, faqat o'qish, xato login takrorlanmaydi, eski natija yo'qolmaydi (sun'iy ma'lumot)."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import config
import core
import db
import services_morning as morning
from services_didox import DidoxError
from tests.conftest import DEMO_FIRM
from tests.test_dashboard import PASSWORD, client
from tests.test_today import row, session_with

NOW = datetime(2026, 5, 20, 9, 0, tzinfo=timezone(timedelta(hours=5)))
OLD = NOW - timedelta(days=1)


@pytest.fixture
def world(monkeypatch):
    user = db.create_user("ega", PASSWORD, "owner")
    db.consume_link_code(db.create_link_code(user["id"]), 777)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:TEST")
    monkeypatch.setattr(core, "session_id", lambda u, f: "today")
    s = session_with([row(1, "matched", status="duplicate")], OLD)
    s.ehf_summary = {"coverage": {"in": True, "out": True}}
    w = type("W", (), {"s": s, "loads": 0, "sent": [], "error": None, "coverage": True, "onec": True})()

    async def status(_f):
        return {"ok": w.onec}

    async def load(session, *a):
        w.loads += 1
        if w.error:
            raise w.error
        session.didox = [row(1, "matched", status="duplicate"), row(2, "missing")]
        session.ehf_summary = {"coverage": {"in": True, "out": w.coverage}}
        session.analyzed_with["didox_loaded_at"] = w.now.isoformat()

    async def send(tg, text):
        w.sent.append((tg, text))

    def tick(now=NOW):
        w.now = now
        asyncio.run(morning.tick(now, send))
    w.tick = tick
    monkeypatch.setattr(core, "onec_status", status)
    monkeypatch.setattr(core, "load_didox", load)
    return w


def test_runs_once_a_day_and_sends_short_list(world):
    world.tick(NOW - timedelta(hours=1))  # 08:00 — hali erta
    assert world.loads == 0
    for m in (0, 1, 60):
        world.tick(NOW + timedelta(minutes=m))
    assert world.loads == 1 and len(world.sent) == 1
    tg, text = world.sent[0]
    assert tg == 777 and "Bugun, 20-may" in text and "🔴 1 ta kirim faktura 1C ga kiritilmagan" in text and "so‘m" not in text
    world.tick(NOW + timedelta(days=1))
    assert world.loads == 2 and len(world.sent) == 2


def test_state_survives_restart(world):
    world.tick()
    core.SESSIONS.clear()
    assert core.get_session("today", DEMO_FIRM).auto["sent"] is True
    world.tick(NOW + timedelta(minutes=5))
    assert world.loads == 1 and len(world.sent) == 1


def test_disabled_late_or_already_refreshed_makes_no_requests(world):
    world.tick(NOW + timedelta(hours=12))
    config.save_settings({"morning_enabled": False})
    world.tick()
    assert world.loads == 0 and not world.sent
    config.save_settings({"morning_enabled": True})
    world.s.analyzed_with["didox_loaded_at"] = (NOW - timedelta(minutes=30)).isoformat()
    world.tick()
    assert world.loads == 0 and len(world.sent) == 1


def test_network_error_retries_three_times_then_reports(world):
    world.error = DidoxError("Tarmoq <yo'q>")
    for m in range(0, 120, 5):
        world.tick(NOW + timedelta(minutes=m))
    assert world.loads == 3 and len(world.sent) == 1
    assert "Yangilab bo‘lmadi: Tarmoq &lt;yo&#x27;q&gt;" in world.sent[0][1]


def test_rejected_login_is_never_retried_until_manual_success(world):
    world.error = DidoxError("rad")
    world.error.auth = True
    for d in range(3):
        world.tick(NOW + timedelta(days=d))
    assert world.loads == 1 and len(world.sent) == 3
    world.error = None
    world.s.analyzed_with["didox_loaded_at"] = (NOW + timedelta(days=2, hours=3)).isoformat()  # qo'lda yangilandi
    world.tick(NOW + timedelta(days=3))
    assert world.loads == 2


def test_incomplete_1c_keeps_yesterdays_result(world):
    world.coverage = False
    world.tick()
    assert [r["reconcile"] for r in world.s.didox] == ["matched"] and world.s.analyzed_with["didox_loaded_at"] == OLD.isoformat()
    world.onec = False
    world.tick(NOW + timedelta(minutes=20))
    assert world.loads == 1  # 1C ishlamasa fakturalar behuda o'qilmaydi


def test_edocs_rejection_is_marked_as_auth(monkeypatch):
    import services_didox
    import services_edocs_api
    from services_edocs import EdocsAuthError, EdocsError
    for err, want in ((EdocsAuthError("x"), True), (EdocsError("x"), False)):
        async def boom(*a, **k):
            raise err
        monkeypatch.setattr(services_edocs_api, "fetch_invoices", boom)
        with pytest.raises(DidoxError) as e:
            asyncio.run(services_didox.fetch_invoices({"edocs_enabled": True}))
        assert e.value.auth is want and e.value.status == 400


def test_api_only_admin_changes_and_test_needs_link():
    c, h = client("accountant")
    assert c.get("/api/morning", headers=h).json()["time"] == "08:30"
    assert c.post("/api/morning", headers=h, json={"enabled": False, "time": "09:00"}).status_code == 403
    assert c.post("/api/morning/test", headers=h).status_code == 400
    db.create_user("boss", PASSWORD, "owner")
    c.post("/api/auth/login", json={"username": "boss", "password": PASSWORD})
    assert c.post("/api/morning", headers=h, json={"enabled": True, "time": "25:00"}).status_code == 400
    assert c.post("/api/morning", headers=h, json={"enabled": True, "time": "07:15"}).json()["time"] == "07:15"


def test_token_is_written_without_touching_other_settings(tmp_path):
    from telegram_setup import TOKEN_RE, write_token
    env = tmp_path / ".env"
    env.write_text("A=1\nTELEGRAM_BOT_TOKEN=old\nB=2\n")
    write_token("new", env)
    assert env.read_text() == "A=1\nB=2\nTELEGRAM_BOT_TOKEN=new\n" and env.stat().st_mode & 0o777 == 0o600
    assert TOKEN_RE.fullmatch("123456:" + "a" * 35) and not TOKEN_RE.fullmatch("salom")


def test_rate_limit_waits_an_hour_between_tries(world):
    world.error = DidoxError("kuting")
    world.error.wait_seconds = 3600
    for m in range(0, 121, 5):
        world.tick(NOW + timedelta(minutes=m))
    assert world.loads == 3  # 0, 60, 120-daqiqa


def test_edocs_429_login_is_not_repeated_but_reading_waits(monkeypatch):
    import httpx
    import services_edocs_api as api
    from services_edocs import EdocsLimitError
    from tests.test_edocs_api import SETTINGS
    calls, slept = [], []
    real_sleep = asyncio.sleep

    async def sleep(s):
        slept.append(s)
        await real_sleep(0)
    monkeypatch.setattr(api.asyncio, "sleep", sleep)

    def login_limited(req):
        calls.append(req.method)
        return httpx.Response(429, headers={"Retry-After": "7200"})
    with pytest.raises(EdocsLimitError) as e:
        asyncio.run(api.check_connection(SETTINGS, transport=httpx.MockTransport(login_limited)))
    assert calls == ["POST"] and e.value.seconds == 7200

    tries = []

    def read_limited_once(req):
        if req.method == "POST":
            return httpx.Response(200, json={"token": "t"})
        tries.append(1)
        return httpx.Response(429, headers={"Retry-After": "5"}) if len(tries) == 1 else httpx.Response(200, json={"tin": SETTINGS["inn"]})
    asyncio.run(api.check_connection(SETTINGS, transport=httpx.MockTransport(read_limited_once)))
    assert len(tries) == 2 and 5 in slept
