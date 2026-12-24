"""BUXGALTER AI — Telegram bot (aiogram 3) + Telegram Mini App tugmasi.

Odatda main.py bilan birga ishga tushadi (bitta jarayon — Web App va bot sessiyalari umumiy).
Alohida ishga tushirish:  .venv/bin/python bot.py
"""
from __future__ import annotations

import asyncio
import html
import io
import logging
import re
import time
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, BufferedInputFile, CallbackQuery, ErrorEvent, InlineKeyboardButton,
                           InlineKeyboardMarkup, KeyboardButton, MenuButtonWebApp, Message, ReplyKeyboardMarkup, WebAppInfo)

import auth
import config
import core
import db
import services_ai
import services_business as business
import services_files1c as files1c
import services_morning
import services_today
from services_1c import ODataError
from services_vipiska import StatementError

log = logging.getLogger("buxgalter.bot")
router = Router()
# Faqat shaxsiy chat: bot guruhga qo'shilsa ham firma ma'lumoti begonalarga ko'rinmaydi
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

USERNAME = ""  # Telegram bergan bot nomi (@siz) — "Telegram'ni bog'lash" havolasi uchun
PAGE = 10

# Pastdagi doimiy tugmalar — buyruqlarni yodlash shart emas
B_REPORTS = "📊 Hisobotlar"
B_TODAY, B_BANK, B_ASK, B_FIRM = "☀️ Bugungi ishlar", "🏦 Vipiska tekshirish", "💬 Savol berish", "🏢 Firmani almashtirish"
MENU = ReplyKeyboardMarkup(resize_keyboard=True, is_persistent=True, keyboard=[
    [KeyboardButton(text=B_TODAY), KeyboardButton(text=B_REPORTS)],
    [KeyboardButton(text=B_BANK), KeyboardButton(text=B_ASK)],
    [KeyboardButton(text=B_FIRM)]])

WEBAPP_TEXT = "📱 Buxgalter AI Web App'ni ochish"


def money(v: float) -> str:
    return f"{v:,.0f}".replace(",", " ") + " so'm"


def md_to_html(text: str) -> str:
    """Gemini Markdown → Telegram HTML (xavfsiz)."""
    t = html.escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<i>\1</i>", t)
    t = re.sub(r"(?m)^- ", "• ", t)
    return t[:4000]


def webapp_button(text: str = WEBAPP_TEXT) -> InlineKeyboardButton | None:
    if config.WEBAPP_URL.startswith("https://"):
        return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=config.WEBAPP_URL))
    return None


async def deny(m: Message) -> None:
    await m.answer("🔐 Avval botni o'z akkauntingizga bog'lang:\n\n"
                   "1. Kompyuterda dasturni oching\n"
                   "2. <b>Sozlamalar → Akkaunt va Telegram → Kod olish</b>\n"
                   "3. Chiqqan 6 xonali kodni shu yerga yozing")


def user_of(tg_id: int | None) -> dict | None:
    return db.get_user_by_telegram(tg_id) if tg_id else None


def firm_of(user: dict) -> dict | None:
    """Foydalanuvchining Telegram'dagi joriy firmasi (tanlanmagan bo'lsa — birinchi ruxsat etilgani)."""
    firms = db.list_firms(user)
    if not firms:
        return None
    chosen = next((f for f in firms if f["id"] == user.get("tg_firm_id")), firms[0])
    if chosen["id"] != user.get("tg_firm_id"):
        db.set_telegram_firm(user["id"], chosen["id"])
    return chosen


def context_of(tg_id: int | None) -> tuple[dict, dict, core.Session] | None:
    user = user_of(tg_id)
    if not user:
        return None
    if user['role'] == 'business_owner':
        return None  # Firma egasining Telegram funksiyalari keyingi bosqichda.
    firm = firm_of(user)
    if not firm:
        return None
    return user, firm, core.get_session(core.session_id(user["id"], firm["id"]), firm["id"])


async def need_context(m: Message) -> tuple[dict, dict, core.Session] | None:
    u=user_of(m.from_user.id if m.from_user else None)
    if u and u['role']=='business_owner':
        await m.answer('Firma egasi uchun ma’lumotlar hozircha faqat dasturning o‘zida ko‘rinadi.')
        return None
    ctx = context_of(m.from_user.id if m.from_user else None)
    if ctx is None:
        if user_of(m.from_user.id if m.from_user else None):
            await m.answer("⚠️ Sizga hech qanday firma biriktirilmagan — \"Egasi\"ga murojaat qiling.")
        else:
            await deny(m)
    return ctx


def file_mode(snap: dict) -> bool:
    """1C ga to'g'ridan-to'g'ri ulanmagan: eksport fayllari bo'yicha yoki ko'rish rejimida tahlil qilingan."""
    return bool(snap.get("files_mode") or snap.get("offline"))


def source_label(snap: dict) -> str:
    if snap.get("files_mode"):
        return "eksport fayllari"
    if snap.get("offline"):
        return "ulanmagan — ko'rish rejimi"
    return "Demo baza" if snap.get("onec_mode") == "demo" else "ulangan"


def summary_text(snap: dict, firm: dict, title: str = "🏦 Vipiska tahlili") -> str:
    k = snap["kpis"]
    lines = [f"🏢 <b>{html.escape(firm['name'])}</b>",
             f"<b>{title}</b>: {html.escape(snap.get('source') or '')}",
             f"1C: {source_label(snap)}", "",
             f"Jami qatorlar: <b>{k['total']}</b>",
             f"🛡️ Dublikat (1C da bor, bloklandi): <b>{k['duplicates']}</b>",
             f"🟡 Yangi (kiritishga tayyor): <b>{k['ready']}</b> — {money(k['ready_sum'])}",
             f"🔴 Farq bor: <b>{k['discrepancies']}</b>",
             f"🧠 Tarixdan aniqlangan schyotlar: <b>{k['learned']}/{k['learned_base']} ({k['learned_pct']}%)</b>"]
    if k["posted"]:
        lines.append(f"✅ Qoralama yozilgan: <b>{k['posted']}</b>")
    for w in snap.get("warnings", [])[:5]:
        lines.append(f"⚠️ {html.escape(w)}")
    news = [r for r in snap["rows"] if (files1c.exportable(r) if file_mode(snap) else r["selectable"])]
    if news:
        lines += ["", "<b>Yangi qatorlar:</b>"]
        for r in news[:15]:
            icon = "🧠" if r["account_source"] == "history" else "🤖"
            arrow = "⬇️" if r["direction"] == "kirim" else "⬆️"
            lines.append(f"{arrow} №{html.escape(r['number'])} {html.escape(r['counterparty_name'][:32])} — "
                         f"{money(r['amount'])} → <b>{r['account']}</b> {icon}")
    shown = set()
    for r in snap["rows"]:
        if r["status"] == "discrepancy":
            lines.append(f"🔴 №{html.escape(r['number'])} {html.escape(r['counterparty_name'][:32])}: "
                         f"{html.escape('; '.join(r['diffs']))}")
        elif r["blockers"] and r["blockers"][0] not in shown:
            shown.add(r["blockers"][0])
            lines.append(f"⚠️ №{html.escape(r['number'])}: {html.escape(r['blockers'][0])}")
    return "\n".join(lines)[:4000]


def post_button(session: core.Session, mode: str, ids: list[str], text: str) -> InlineKeyboardButton:
    """Tugma aniq firma + aniq qatorlarga bog'lanadi. Firma almashsa yoki yangi vipiska yuklansa ham,
    eski tugma faqat o'zi ko'rsatgan qatorlarni o'z firmasiga yozadi (yoki eskirgan deb rad etiladi)."""
    token = core.remember_batch(session, mode, ids)
    return InlineKeyboardButton(text=text, callback_data=f"post:{session.firm_id}:{token}")


def result_keyboard(snap: dict, user: dict, session: core.Session, mode: str = "vipiska") -> InlineKeyboardMarkup:
    rows = []
    if mode == "vipiska" and file_mode(snap):  # 1C ga ulanmagan — import fayli (1C da "Загрузить")
        n = sum(1 for r in snap["rows"] if files1c.exportable(r) and not r.get("exported_at"))
        if n and user["role"] in auth.CAN_POST:
            rows.append([InlineKeyboardButton(text=f"📤 1C import fayli ({n} ta yangi)",
                                              callback_data=f"export:{session.firm_id}")])
    else:
        ready_ids = [r["id"] for r in snap["rows"] if r["selectable"]]
        write = snap.get("write") or {}
        if snap.get("onec_mode") == "live":  # haqiqiy 1C: faqat ruxsat bilan va limit doirasida
            ready_ids = ready_ids[:write.get("limit", 1)] if write.get("enabled") else []
        if ready_ids and user["role"] in auth.CAN_POST:
            rows.append([post_button(session, mode, ready_ids, f"✅ Yangilarini 1C ga kiritish ({len(ready_ids)})")])
    btn = webapp_button("📱 Web App'da ko'rish")
    if btn:
        rows.append([btn])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(CommandStart())
async def cmd_start(m: Message, command: CommandObject | None = None) -> None:
    code = (command.args or "").strip() if command else ""
    if re.fullmatch(r"\d{6}", code):  # dasturdagi «Telegram'da ochish» havolasi — kodni qo'lda yozish shart emas
        return await _link(m, code)
    ctx = await need_context(m)
    if ctx:
        await welcome(m, ctx[0], ctx[1])


@router.message(Command("yordam", "help"))
async def cmd_help(m: Message) -> None:
    ctx = await need_context(m)
    if ctx:
        await welcome(m, ctx[0], ctx[1])


async def welcome(m: Message, user: dict, firm: dict) -> None:
    await m.answer(
        f"🏦 Salom, {html.escape(user['full_name'] or user['username'])}!\n"
        f"Firma: <b>{html.escape(firm['name'])}</b>\n\n"
        "☀️ <b>Bugungi ishlar</b> — bugun nima qilish kerakligi\n"
        "📊 <b>Hisobotlar</b> — kim bizga qarz, biz kimga qarzmiz\n"
        "🏦 <b>Vipiska tekshirish</b> — bank faylini yuborasiz, 1C bilan solishtiraman\n"
        "💬 <b>Savol berish</b> — oddiy so'z bilan so'raysiz\n\n"
        "Har kuni ertalab ishlar ro'yxatini o'zim yuboraman.", reply_markup=MENU)
    if btn := webapp_button():
        await m.answer("Dasturni telefonda ochish:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn]]))


async def _link(m: Message, code: str) -> None:
    tg_id = m.from_user.id
    key = f"tg:{tg_id}"
    if db.login_locked_for(key):
        await m.answer("⛔ Juda ko'p xato urinish. 15 daqiqadan keyin qayta urining.")
        return
    user = db.consume_link_code(code, tg_id)
    if not user:
        db.register_login_failure(key, db.LOGIN_MAX_FAILS)
        await m.answer("⚠️ Kod noto'g'ri yoki eskirgan. Dasturda «Kod olish»ni bosib, yangisini oling.")
        return
    db.reset_login_failures(key)
    db.audit(user["id"], None, "telegram_linked", telegram_id=tg_id)
    await m.answer(f"✅ Bog'landi: <b>{html.escape(user['username'])}</b> ({user['role_label']})")
    ctx = await need_context(m)
    if ctx:
        await welcome(m, ctx[0], ctx[1])


@router.message(Command("link"))
async def cmd_link(m: Message, command: CommandObject) -> None:
    await _link(m, command.args or "")


@router.message(F.text.regexp(r"^\s*\d{6}\s*$"))
async def plain_code(m: Message) -> None:
    if user_of(m.from_user.id):
        return await on_text(m)
    await _link(m, m.text)


def firms_keyboard(user: dict, current_id: int | None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=("✅ " if f["id"] == current_id else "🏢 ") + f"{f['name'][:45]}"
                              + (f" · {f['inn']}" if f["inn"] else ""), callback_data=f"firm:{f['id']}")]
        for f in db.list_firms(user)])


def today_keyboard(session: core.Session) -> InlineKeyboardMarkup | None:
    """Har ish ostida — aynan shu qatorlarni ochadigan tugma."""
    items = [i for i in services_today.build(session)["items"] if i["level"] in services_morning.ICONS and i["count"]]
    rows = [[InlineKeyboardButton(text=f"{services_morning.ICONS[i['level']]} {i['title']}"[:60],
                                  callback_data=f"task:{session.firm_id}:{i['id']}:0")] for i in items]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def task_view(session: core.Session, code: str, start: int) -> tuple[str, InlineKeyboardMarkup | None] | None:
    """Bitta ishning qatorlari, PAGE tadan. Saqlangan natijadan — 1C yoki E-DOCS ga so'rov yo'q."""
    item = next((i for i in services_today.build(session)["items"] if i["id"] == code and i["count"]), None)
    if not item or start >= item["count"]:
        return None
    by_id = {r["id"]: r for r in (session.didox if item["page"] == "didox" else session.vipiska)}
    lines = [f"<b>{html.escape(item['title'])}</b>", f"👉 {html.escape(item['help'])}", ""]
    for rid in item["ids"][start:start + PAGE]:
        r = by_id[rid]
        day = ".".join(reversed(str(r["date"])[:10].split("-")))
        lines.append(f"• №{html.escape(str(r['number'] or '—')[:30])}, {day}\n   {html.escape((r['counterparty_name'] or '—')[:45])}"
                     f"\n   <b>{money(abs(r['amount']))}</b>")
    left = item["count"] - start - PAGE
    kb = None
    if left > 0:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text=f"Yana {min(left, PAGE)} ta ({left} ta qoldi)", callback_data=f"task:{session.firm_id}:{code}:{start + PAGE}")]])
    return "\n".join(lines)[:4000], kb


@router.message(Command("bugun"))
@router.message(F.text == B_TODAY)
async def cmd_bugun(m: Message) -> None:
    ctx = await need_context(m)
    if ctx:
        await m.answer(services_morning.text(ctx[2], ctx[1], datetime.now().astimezone()), reply_markup=today_keyboard(ctx[2]))


@router.callback_query(F.data.regexp(r"^task:\d+:[a-z0-9_]+:\d+$"))
async def cb_task(c: CallbackQuery) -> None:
    ctx = await firm_context(c)
    if not ctx:
        return
    _, _, code, start = c.data.split(":")
    view = task_view(ctx[2], code, int(start))
    if not view:
        return await c.answer("Ro'yxat yangilangan. «Bugungi ishlar»ni qayta bosing.", show_alert=True)
    await c.answer()
    await c.message.answer(view[0], reply_markup=view[1])


# ---------------------------------------------------------------- hisobotlar: 4010, 6010, 4310, 6310
REPORT_LABELS = {"4010": "👥 Mijozlar bizga qarz", "6010": "🏭 Biz qarzdormiz", "4310": "➡️ Bergan avansimiz", "6310": "⬅️ Olgan avansimiz"}
REPORT_KEEP = 300  # soniya: keyingi sahifa va Excel aynan ko'rilgan natijadan
_reports: dict[tuple, tuple[float, dict]] = {}


def reports_keyboard(firm_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{label} · {code}", callback_data=f"acc:{firm_id}:{code}:0")] for code, label in REPORT_LABELS.items()]
        + [[InlineKeyboardButton(text="🧮 Hammasi bir ko'rinishda", callback_data=f"accs:{firm_id}")]])


async def report_data(session: core.Session, code: str, fresh: bool) -> dict:
    key = (session.firm_id, core.onec_fingerprint(session.firm_id), code)
    hit = _reports.get(key)
    if not fresh and hit and time.monotonic() - hit[0] < REPORT_KEEP:
        return hit[1]
    data = await business.account_report(session, code)
    if len(_reports) > 100:
        _reports.clear()
    _reports[key] = (time.monotonic(), data)
    return data


def report_view(data: dict, firm: dict, start: int) -> tuple[str, InlineKeyboardMarkup]:
    rows, code = data["rows"], data["code"]
    day = ".".join(reversed(data["as_of"].split("-")))
    lines = [f"<b>{code} — {html.escape(data['title'])}</b>", f"{html.escape(firm['name'])}, {day} holatiga", ""]
    if start == 0:
        lines += [f"Jami: <b>{money(data['total'])}</b> ({len(rows)} ta kontragent)"]
        if data["reversed"]:
            lines += [f"⚠️ {html.escape(data['reversed_title'])}: {money(data['reversed_total'])} ({len(data['reversed'])} ta, Excelda)"]
        lines.append("")
    if not rows:
        lines.append("Qoldiq yo'q.")
    lines += [f"{i}. {html.escape(r['name'][:45])}\n    <b>{money(r['amount'])}</b>" for i, r in enumerate(rows[start:start + PAGE], start + 1)]
    kb, left = [], len(rows) - start - PAGE
    if left > 0:
        kb.append([InlineKeyboardButton(text=f"Yana {min(left, PAGE)} ta ({left} ta qoldi)", callback_data=f"acc:{firm['id']}:{code}:{start + PAGE}")])
    if rows or data["reversed"]:
        kb.append([InlineKeyboardButton(text="📎 To'liq ro'yxat (Excel)", callback_data=f"accx:{firm['id']}:{code}")])
    return "\n".join(lines)[:4000], InlineKeyboardMarkup(inline_keyboard=kb)


async def send_report(m: Message, firm: dict, session: core.Session, code: str, start: int = 0) -> None:
    wait = await m.answer("⏳ 1C dan o'qiyapman…") if start == 0 else None
    try:
        data = await report_data(session, code, fresh=start == 0)
    except (ODataError, ValueError) as e:
        text = f"⚠️ {html.escape(business.explain(e))}"
        await (wait.edit_text(text) if wait else m.answer(text))
        return
    text, kb = report_view(data, firm, start)
    await (wait.edit_text(text, reply_markup=kb) if wait else m.answer(text, reply_markup=kb))


@router.message(Command("hisobot"))
@router.message(F.text == B_REPORTS)
@router.message(F.text.casefold().in_({"hisobot", "hisobotlar", "qarzdorlar", "qarzlar"}))
async def cmd_reports(m: Message) -> None:
    ctx = await need_context(m)
    if ctx:
        await m.answer("📊 Qaysi hisobot kerak?\nSchyot raqamini yozsangiz ham bo'ladi, masalan <b>4010</b>.", reply_markup=reports_keyboard(ctx[1]["id"]))


@router.message(F.text.regexp(r"^\s*(40|60|43|63)\.?10\s*$"))
async def report_by_number(m: Message) -> None:
    ctx = await need_context(m)
    if ctx:
        await send_report(m, ctx[1], ctx[2], re.sub(r"\D", "", m.text))


async def firm_context(c: CallbackQuery) -> tuple[dict, dict, core.Session] | None:
    """Tugma chiqqan firma hali ham joriy firmami — boshqa firma raqamlari adashib ko'rinmasin."""
    ctx = context_of(c.from_user.id)
    if not ctx:
        await c.answer("Ruxsat yo'q", show_alert=True)
    elif int(c.data.split(":")[1]) != ctx[1]["id"]:
        await c.answer("Bu boshqa firmaning tugmasi. Pastdagi menyudan qayta oching.", show_alert=True)
    else:
        return ctx
    return None


@router.callback_query(F.data.regexp(r"^acc:\d+:(4010|6010|4310|6310):\d+$"))
async def cb_report(c: CallbackQuery) -> None:
    ctx = await firm_context(c)
    if ctx:
        await c.answer()
        _, _, code, start = c.data.split(":")
        await send_report(c.message, ctx[1], ctx[2], code, int(start))


@router.callback_query(F.data.regexp(r"^accs:\d+$"))
async def cb_reports_all(c: CallbackQuery) -> None:
    ctx = await firm_context(c)
    if not ctx:
        return
    await c.answer()
    _user, firm, session = ctx
    wait = await c.message.answer("⏳ 1C dan o'qiyapman…")
    lines = [f"🧮 <b>{html.escape(firm['name'])}</b>", ""]
    try:
        for code, label in REPORT_LABELS.items():
            d = await business.account_report(session, code, names=False)
            lines.append(f"{label} ({code})\n    <b>{money(d['total'])}</b> — {len(d['rows'])} ta")
            if d["reversed"]:
                lines.append(f"    ⚠️ {html.escape(d['reversed_title'])}: {money(d['reversed_total'])}")
    except (ODataError, ValueError) as e:
        return await wait.edit_text(f"⚠️ {html.escape(business.explain(e))}")
    await wait.edit_text("\n".join(lines), reply_markup=reports_keyboard(firm["id"]))


@router.callback_query(F.data.regexp(r"^accx:\d+:(4010|6010|4310|6310)$"))
async def cb_report_excel(c: CallbackQuery) -> None:
    ctx = await firm_context(c)
    if not ctx:
        return
    await c.answer("Tayyorlanmoqda…")
    code = c.data.split(":")[2]
    try:
        data = await report_data(ctx[2], code, fresh=False)
    except (ODataError, ValueError) as e:
        return await c.message.answer(f"⚠️ {html.escape(business.explain(e))}")
    await c.message.answer_document(BufferedInputFile(business.account_xlsx(data, ctx[1]["name"]), f"{code}_{data['as_of']}.xlsx"),
                                    caption=f"{code} — {html.escape(data['title'])}")


@router.message(F.text == B_BANK)
async def ask_file(m: Message) -> None:
    ctx = await need_context(m)
    if ctx:
        await m.answer(f"📎 Bank vipiskasi faylini shu yerga yuboring (Excel, CSV yoki 1C .txt).\n"
                       f"Firma: <b>{html.escape(ctx[1]['name'])}</b>\n\nTekshiraman, 1C da hech narsa o'zgarmaydi.")


@router.message(F.text == B_ASK)
async def ask_question(m: Message) -> None:
    if await need_context(m):
        await m.answer("💬 Savolingizni oddiy yozing. Masalan:\n\n• <i>Bu oy eng ko'p kimga to'ladik?</i>\n"
                       "• <i>Qaysi fakturalar 1C ga kiritilmagan?</i>")


@router.message(Command("firma"))
@router.message(F.text == B_FIRM)
async def cmd_firma(m: Message) -> None:
    ctx = await need_context(m)
    if ctx:
        user, firm, _ = ctx
        await m.answer("🏢 Qaysi firma bilan ishlaymiz?", reply_markup=firms_keyboard(user, firm["id"]))


@router.callback_query(F.data == "firms")
async def cb_firms(c: CallbackQuery) -> None:
    ctx = context_of(c.from_user.id)
    if not ctx:
        return await c.answer("Ruxsat yo'q", show_alert=True)
    await c.answer()
    await c.message.answer("🏢 Qaysi firma bilan ishlaymiz?", reply_markup=firms_keyboard(ctx[0], ctx[1]["id"]))


@router.callback_query(F.data.startswith("firm:"))
async def cb_firm_select(c: CallbackQuery) -> None:
    user = user_of(c.from_user.id)
    firm_id = int(c.data.split(":", 1)[1])
    if not user or not db.user_can_access(user, firm_id):
        return await c.answer("Bu firmaga kirish huquqingiz yo'q", show_alert=True)
    db.set_telegram_firm(user["id"], firm_id)
    firm = db.get_firm(firm_id)
    await c.answer(f"Tanlandi: {firm['name']}")
    await c.message.edit_text(f"✅ Joriy firma: 🏢 <b>{html.escape(firm['name'])}</b>")


@router.message(Command("namuna"))
async def cmd_sample(m: Message) -> None:
    if not await need_context(m):
        return
    if not config.SAMPLE_VIPISKA.exists():
        from demo_data import build_sample_xlsx
        build_sample_xlsx(config.SAMPLE_VIPISKA)
    await m.answer_document(BufferedInputFile(config.SAMPLE_VIPISKA.read_bytes(), "sample_bank_vipiska.xlsx"),
                            caption="🧪 Test vipiska (Demo firma uchun): 14 qator — 3 ta dublikat, 1 ta farqli, "
                                    "1 ta ish haqi (vedomost bilan) va 9 ta yangi.\n"
                                    "Demo firmada shu faylni menga qayta yuboring — tahlil qilaman.")


@router.callback_query(F.data == "sample")
async def cb_sample(c: CallbackQuery) -> None:
    ctx = context_of(c.from_user.id)
    if not ctx:
        return await c.answer("Ruxsat yo'q", show_alert=True)
    user, firm, session = ctx
    await c.answer("Tahlil qilinmoqda…")
    try:
        snap = await core.load_sample(session)
    except (StatementError, ODataError) as e:
        return await c.message.answer(f"⚠️ {html.escape(str(e))}")
    await c.message.answer(summary_text(snap, firm), reply_markup=result_keyboard(snap, user, session))


@router.message(F.document)
async def on_document(m: Message, bot: Bot) -> None:
    ctx = await need_context(m)
    if not ctx:
        return
    user, firm, session = ctx
    doc = m.document
    if doc.file_size and doc.file_size > 10 * 1024 * 1024:
        return await m.answer("⚠️ Fayl juda katta. 10 MB gacha bo'lsin.")
    wait = await m.answer(f"⏳ 🏢 {html.escape(firm['name'])}: vipiska o'qilmoqda, 1C bilan solishtirilmoqda…")
    buf = io.BytesIO()
    await bot.download(doc, destination=buf)
    try:
        snap = await core.load_statement(session, doc.file_name or "vipiska.xlsx", buf.getvalue())
    except (StatementError, ODataError) as e:
        return await wait.edit_text(f"⚠️ {html.escape(str(e))}")
    db.audit(user["id"], firm["id"], "vipiska_uploaded", file=doc.file_name, rows=len(snap["rows"]), via="telegram")
    await wait.edit_text(summary_text(snap, firm), reply_markup=result_keyboard(snap, user, session))


@router.callback_query(F.data.startswith("post:") | (F.data == "confirm"))
async def cb_post(c: CallbackQuery) -> None:
    user = user_of(c.from_user.id)
    if not user:
        return await c.answer("Ruxsat yo'q", show_alert=True)
    parts = (c.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit():  # eski formatdagi (firmasiz) tugma
        return await c.answer("Bu tugma eskirgan — vipiskani qayta yuboring", show_alert=True)
    firm_id, token = int(parts[1]), parts[2]
    if not db.user_can_access(user, firm_id):
        return await c.answer("Bu firmaga kirish huquqingiz yo'q", show_alert=True)
    if user["role"] not in auth.CAN_POST:
        return await c.answer("\"Kuzatuvchi\" roli 1C ga yoza olmaydi", show_alert=True)
    firm = db.get_firm(firm_id)
    session = core.get_session(core.session_id(user["id"], firm_id), firm_id)
    batch = session.batches.pop(token, None)
    if not batch:
        return await c.answer("Bu tugma eskirgan yoki allaqachon ishlatilgan — vipiskani qayta yuboring",
                              show_alert=True)
    mode, ids = batch["mode"], batch["ids"]
    if not ids:
        return await c.answer("Kiritish uchun yangi qator yo'q", show_alert=True)
    await c.answer("1C ga yozilmoqda…")
    await c.message.edit_reply_markup(reply_markup=None)  # ikki marta bosishdan himoya
    try:
        res = await core.post(session, mode, ids, by=user["username"])
    except ODataError as e:
        await c.message.answer(f"⚠️ {html.escape(str(e))}")
        return
    db.audit(user["id"], firm["id"], "posted_to_1c", mode=mode, ok=res["ok"], failed=res["failed"], via="telegram")
    lines = [f"🏢 <b>{html.escape(firm['name'])}</b>",
             f"<b>1C natijasi</b>: ✅ {res['ok']} ta qoralama yaratildi, ⛔ {res['failed']} ta o'tkazib yuborildi", ""]
    by_id = {r["id"]: r for r in res["rows"]}
    for r in res["results"]:
        row = by_id.get(r["id"], {})
        lines.append(f"{'✅' if r['ok'] else '⛔'} №{html.escape(str(row.get('number', '')))} — {html.escape(r['message'])}")
    lines.append("\n<i>Hujjatlar 1C da qoralama (Posted=false). Tekshirib, 1C ning o'zida o'tkazing.</i>")
    kb = [[b]] if (b := webapp_button("📱 Web App'da ko'rish")) else []
    await c.message.answer("\n".join(lines)[:4000], reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@router.callback_query(F.data.startswith("export:"))
async def cb_export(c: CallbackQuery) -> None:
    """1C import fayli (1CClientBankExchange) — chatga fayl sifatida. 1C ga dastur o'zi hech narsa yozmaydi."""
    user = user_of(c.from_user.id)
    parts = (c.data or "").split(":")
    if not user or len(parts) != 2 or not parts[1].isdigit():
        return await c.answer("Ruxsat yo'q", show_alert=True)
    firm_id = int(parts[1])
    if not db.user_can_access(user, firm_id):
        return await c.answer("Bu firmaga kirish huquqingiz yo'q", show_alert=True)
    if user["role"] not in auth.CAN_POST:
        return await c.answer("\"Kuzatuvchi\" roli import faylini tayyorlay olmaydi", show_alert=True)
    session = core.get_session(core.session_id(user["id"], firm_id), firm_id)
    try:
        async with session.lock:
            content, rows = core.export_client_bank(session)
    except (ValueError, files1c.ExportFileError) as e:
        return await c.answer(str(e)[:190], show_alert=True)
    await c.answer("Fayl tayyor")
    await c.message.edit_reply_markup(reply_markup=None)
    db.audit(user["id"], firm_id, "onec_import_file", rows=len(rows), sum=round(sum(r["amount"] for r in rows), 2),
             numbers=[r["number"] for r in rows][:200], via="telegram")
    firm = db.get_firm(firm_id)
    await c.message.answer_document(
        BufferedInputFile(content, core.export_filename(firm_id, rows)),
        caption=(f"🏢 <b>{html.escape(firm['name'])}</b>: 📤 {len(rows)} ta yangi qator — "
                 f"{money(sum(r['amount'] for r in rows))}\n\n"
                 "1C da: <b>Банк и касса → Банковские выписки → Загрузить</b> → shu faylni tanlang → ro'yxatni "
                 "tekshirib <b>Загрузить</b>.\n<i>Faylda schyot yo'q — 1C schyotni shartnoma sozlamasidan qo'yadi; "
                 "Web App'dagi 📋 tekshiruv ro'yxati bilan solishtiring.</i>"))


@router.message(F.text)
async def on_text(m: Message) -> None:
    ctx = await need_context(m)
    if not ctx:
        return
    user, _firm, session = ctx
    await m.bot.send_chat_action(m.chat.id, "typing")
    res = await services_ai.chat(session, m.text, "didox" if "didox" in m.text.lower() else "vipiska")
    kb = []
    for card in res["cards"]:
        if card["type"] == "confirm_post" and user["role"] in auth.CAN_POST:
            kb.append([post_button(session, card["mode"], card["ids"],
                                   f"✅ Tasdiqlash: {card['count']} ta hujjat ({money(card['total'])})")])
    await m.answer(md_to_html(res["reply"]), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None)


@router.message()
async def on_other(m: Message) -> None:
    """Rasm, ovoz, stiker va h.k."""
    if await need_context(m):
        await m.answer("Men matn va bank faylini (Excel, CSV, .txt) tushunaman. Rasm yoki ovozni hali o'qiy olmayman.", reply_markup=MENU)


@router.errors()
async def on_error(event: ErrorEvent) -> bool:
    """Kutilmagan xatoda foydalanuvchi javobsiz qolmasin. Xato matni chatga ham, logga ham yozilmaydi (unda kalit bo'lishi mumkin)."""
    log.error("Bot xatosi: %s", type(event.exception).__name__)
    upd = event.update
    target = upd.message or (upd.callback_query.message if upd.callback_query else None)
    if target and target.chat.type == "private":
        try:
            await target.answer("⚠️ Kutilmagan xato bo'ldi. Birozdan keyin qayta urinib ko'ring.")
        except Exception:  # noqa: BLE001
            pass
    return True


async def send_text(telegram_id: int, text: str) -> None:
    """Bog'langan foydalanuvchining o'ziga xabar (ertalabki ro'yxat)."""
    async with Bot(config.TELEGRAM_BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML")) as bot:
        await bot.send_message(telegram_id, text[:4000])


def make_dispatcher() -> Dispatcher:
    dp = Dispatcher()
    dp.include_router(router)
    return dp


async def run_polling() -> None:
    global USERNAME
    bot = Bot(config.TELEGRAM_BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = make_dispatcher()
    try:
        USERNAME = (await bot.get_me()).username or ""
        await bot.set_my_commands([BotCommand(command="bugun", description="Bugungi ishlar"),
                                   BotCommand(command="hisobot", description="Qarzlar va avanslar"),
                                   BotCommand(command="firma", description="Firmani almashtirish"),
                                   BotCommand(command="yordam", description="Bot nimalar qila oladi")])
        if config.WEBAPP_URL.startswith("https://"):
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Buxgalter AI",
                                                                        web_app=WebAppInfo(url=config.WEBAPP_URL)))
    except Exception as e:  # noqa: BLE001
        log.warning("Bot sozlamalari o'rnatilmadi: %s", type(e).__name__)
    try:
        await dp.start_polling(bot, handle_signals=False)
    except Exception as e:  # noqa: BLE001 — bot ishlamasa ham dastur ishlayveradi
        log.error("Telegram bot to'xtadi: %s. telegram.command orqali kalitni qayta kiriting.", type(e).__name__)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if not config.TELEGRAM_BOT_TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN .env faylida ko'rsatilmagan")
    db.init()
    asyncio.run(run_polling())
