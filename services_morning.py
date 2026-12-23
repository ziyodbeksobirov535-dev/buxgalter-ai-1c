"""🌅 Har kuni ertalab: fakturalarni yangilash va «Bugun» ro'yxatini egasining o'z Telegram'iga yuborish.

Faqat o'qiydi: E-DOCS va 1C ga xuddi «Yangilash» tugmasi kabi murojaat qiladi, hech narsa yozmaydi. Firmalar navbat bilan, bittadan.
Login/parol rad etilsa o'zi qayta urinmaydi — odam qo'lda yangilamaguncha kutadi (1C/E-DOCS bloklanib qolmasin).
Kompyuter ertalab o'chiq bo'lsa — yoqilgach bajaradi (WINDOW_HOURS ichida).
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timedelta

import config
import core
import db
import services_today
from services_1c import ODataError
from services_didox import DidoxError

log = logging.getLogger("buxgalter.morning")
WINDOW_HOURS = 12
MAX_TRIES = 3
RETRY_MINUTES = 15
TIME_RE = re.compile(r"(?:0\d|1[01]):[0-5]\d")  # 00:00–11:59: oyna shu kun ichida tugasin
MONTHS = "yanvar fevral mart aprel may iyun iyul avgust sentabr oktabr noyabr dekabr".split()
ICONS = {"bad": "🔴", "warn": "🟡"}


def settings() -> dict:
    s = config.get_settings()
    t = str(s["morning_time"])
    return {"enabled": s["morning_enabled"], "time": t if TIME_RE.fullmatch(t) else config.DEFAULTS["morning_time"]}


def due(now: datetime) -> bool:
    s = settings()
    h, m = map(int, s["time"].split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return s["enabled"] and start <= now < start + timedelta(hours=WINDOW_HOURS)


def targets() -> list[tuple[dict, dict]]:
    """Kim uchun: faol administrator/buxgalter va u avval fakturalarni o'zi yuklagan haqiqiy firmalar."""
    out = []
    for u in db.list_users():
        if not u["active"] or u["role"] not in ("owner", "accountant"):
            continue
        for f in db.list_firms(u):
            if core.firm_settings(f["id"]).get("edocs_enabled") and core.get_session(core.session_id(u["id"], f["id"]), f["id"]).didox:
                out.append((u, f))
    return out


def text(session, firm: dict, now: datetime, error: str = "") -> str:
    """Telegram uchun qisqa ro'yxat. Kontragent nomi va summa yo'q — faqat nima nechta ekani."""
    data = services_today.build(session, now.astimezone())
    lines = [f"☀️ <b>Bugun, {now.day}-{MONTHS[now.month - 1]}</b>", html.escape(firm["name"]), ""]
    if error:
        lines += [f"⚠️ Yangilab bo‘lmadi: {html.escape(error)}", "Oxirgi saqlangan natija:", ""]
    main = [i for i in data["items"] if i["level"] in ICONS and i["id"] != "auto_failed"]
    lines += [f"{ICONS[i['level']]} {html.escape(i['title'])}" for i in main] or ["✅ Hammasi joyida, muhim ish yo‘q."]
    ok = data["ok"]["ehf"]
    if main and ok:
        lines += ["", f"✅ {ok} ta faktura 1C bilan mos"]
    return "\n".join(lines)


def _state(session, today: str) -> dict:
    a = session.auto
    if a.get("date") != today:  # yangi kun; rad etilgan login belgisi saqlanadi
        session.auto = a = {"date": today, "tries": 0, "loaded": False, "sent": False, "send_tries": 0, "error": "",
                            **({"auth_failed_at": a["auth_failed_at"]} if a.get("auth_failed_at") else {})}
    return a


def _loaded_at(session) -> datetime | None:
    try:
        return datetime.fromisoformat(session.analyzed_with.get("didox_loaded_at") or "")
    except ValueError:
        return None


async def refresh(session, now: datetime) -> None:
    """Bitta urinish. To'liq bo'lmasa — kechagi yaxshi natija joyida qoladi."""
    a = session.auto
    a["tries"] += 1
    a["last_try"] = now.isoformat()
    keep = (session.didox, session.didox_source, session.ehf_summary, session.ehf_history, dict(session.analyzed_with))
    try:
        st = await core.onec_status(session.firm_id)  # avval 1C: u ishlamasa yuzlab fakturani behuda o'qimaymiz
        if not st.get("ok"):
            raise DidoxError("1C javob bermadi.")
        await core.load_didox(session)
        if not all((session.ehf_summary.get("coverage") or {"-": False}).values()):
            session.didox, session.didox_source, session.ehf_summary, session.ehf_history, session.analyzed_with = keep
            raise DidoxError("1C to‘liq o‘qilmadi.")
        a.update(loaded=True, error="")
        a.pop("auth_failed_at", None)
    except (DidoxError, ODataError) as e:
        a["error"] = str(e)
        a["wait"] = max(RETRY_MINUTES, -(-getattr(e, "wait_seconds", 0) // 60))
        if getattr(e, "auth", False):
            a["auth_failed_at"] = now.isoformat()
    except Exception:  # fon ishi serverni to'xtatmasin; tafsilot logda
        log.exception("Ertalabki yangilash xatosi (%s)", session.sid)
        a["error"] = "Kutilmagan xato."
    core.save_session(session)


async def run_one(user: dict, firm: dict, now: datetime, send) -> None:
    session = core.get_session(core.session_id(user["id"], firm["id"]), firm["id"])
    a = _state(session, now.date().isoformat())
    loaded = _loaded_at(session)
    blocked = bool(a.get("auth_failed_at"))
    if blocked and loaded and loaded > datetime.fromisoformat(a["auth_failed_at"]):
        a.pop("auth_failed_at")  # odam qo'lda muvaffaqiyatli yangilagan
        blocked = False
    if loaded and loaded.astimezone(now.tzinfo).date() == now.date():
        a.update(loaded=True, error="")  # bugun allaqachon yangilangan — ortiqcha so'rov yo'q
    if not a["loaded"] and not blocked and a["tries"] < MAX_TRIES:
        waited = not a.get("last_try") or now - datetime.fromisoformat(a["last_try"]) >= timedelta(minutes=a.get("wait", RETRY_MINUTES))
        if session.lock.locked() or not waited:
            return
        await refresh(session, now)
        blocked = bool(a.get("auth_failed_at"))
    if blocked and not a["error"]:
        a["error"] = "E-DOCS login yoki parolni qabul qilmadi. Sozlamalardan tekshirib, qo‘lda yangilang."
    finished = a["loaded"] or blocked or a["tries"] >= MAX_TRIES
    if finished and not a["sent"] and a["send_tries"] < MAX_TRIES and user.get("telegram_id") and config.TELEGRAM_BOT_TOKEN:
        a["send_tries"] += 1
        try:
            await send(user["telegram_id"], text(session, firm, now, "" if a["loaded"] else a["error"]))
            a["sent"] = True
        except Exception as e:  # noqa: BLE001 — xato matnida token bo'lishi mumkin, faqat turi yoziladi
            log.warning("Telegram xabari yuborilmadi (%s): %s", session.sid, type(e).__name__)
        core.save_session(session)


async def tick(now: datetime | None = None, send=None) -> None:
    now = now or datetime.now().astimezone()
    if not due(now):
        return
    if send is None:
        from bot import send_text as send
    for user, firm in targets():
        await run_one(user, firm, now, send)


async def loop() -> None:
    await asyncio.sleep(60)  # kompyuter endi yongan bo'lsa — tarmoq ulanib olsin
    while True:
        try:
            await tick()
        except Exception:
            log.exception("Ertalabki ish xatosi")
        await asyncio.sleep(60)
