"""☀️ «Bugun» ekrani: bugun nima qilish kerakligi — oddiy ro'yxat.

Faqat saqlangan natijadan (vipiska va EHF jadvallari) hisoblanadi: 1C, E-DOCS yoki AI ga so'rov yo'q, shuning uchun darhol ochiladi.
Har bir ish: sarlavha, «nima qilish kerak» va aynan shu qatorlarni ochadigan `ids`.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import core
import db
import services_ehf

STATEMENT_OLD_DAYS = 3   # vipiska shuncha kundan eski bo'lsa eslatamiz
EHF_OLD_HOURS = 24

# (kod, daraja, sarlavha, nima qilish kerak). Tartib — ekrandagi tartib.
EHF_TASKS = [
    ("missing_in", "bad", "ta kirim faktura 1C ga kiritilmagan", "1C da kirim hujjatini kiriting."),
    ("missing_out", "bad", "ta sotuv fakturasi 1C da yo‘q", "1C da sotuv hujjatini kiriting."),
    ("counterparty", "bad", "ta fakturada kontragent boshqa", "1C hujjatini ochib, kontragentni fakturadagiga to‘g‘rilang."),
    ("amount", "bad", "ta fakturada summa yoki miqdor farq qiladi", "Faktura va 1C hujjatini solishtirib, xatosini to‘g‘rilang."),
    ("deleted_in_1c", "bad", "ta o‘chirilgan faktura 1C da turibdi", "1C hujjati kerakmi — tekshiring."),
    ("document", "bad", "ta faktura 1C da takror yoki o‘tkazilmagan", "1C da ortiqcha nusxani olib tashlang yoki hujjatni o‘tkazing."),
    ("pending_in", "warn", "ta kirim faktura imzoyingizni kutmoqda", "EHF tizimida ko‘rib, imzolang yoki rad eting."),
    ("onec_only_out", "warn", "ta sotuv 1C da bor, fakturasi topilmadi", "Mijozga faktura yuborilganini tekshiring."),
    ("onec_only_in", "warn", "ta kirim 1C da bor, fakturasi topilmadi", "Yetkazib beruvchidan faktura kelganini tekshiring."),
    ("requisites", "warn", "ta fakturada sana yoki raqam farq qiladi", "1C dagi sana va raqamni fakturaga moslang."),
    ("mxik", "warn", "ta fakturada MXIK kodi boshqa", "1C dagi tovar kartochkasida MXIK kodini tekshiring."),
    ("pending_out", "info", "ta sotuv fakturasini mijoz hali imzolamagan", "Kerak bo‘lsa mijozga eslating."),
    ("partial", "info", "ta fakturada tovar nomi 1C dagidan boshqacha", "Summa mos. Xohlasangiz tovarlarni ko‘zdan kechiring."),
    ("correction", "info", "ta tuzatuvchi faktura", "1C dagi tuzatish hujjati bilan qo‘lda solishtiring."),
    ("unchecked", "info", "ta faktura tekshirilmadi", "1C ulanishini tekshirib, fakturalarni yangilang."),
]
WITH_SUM = {"missing_in", "missing_out", "onec_only_out", "onec_only_in", "bank_new"}


def _item(code: str, level: str, title: str, help: str, page: str, rows: list[dict] | None = None, action: str = "open", button: str = "Ko‘rish") -> dict:
    item = {"id": code, "level": level, "title": title, "help": help, "page": page, "action": action, "button": button,
            "count": len(rows or []), "ids": [r["id"] for r in rows or []]}
    if rows and code in WITH_SUM:
        item["sum"] = round(sum(abs(r["amount"]) for r in rows), 2)
    return item


def _bank(session, today: date) -> tuple[list[dict], int]:
    st, rows = session.statement, [r for r in session.vipiska if r.get("kind") == "bank"]
    if not st or not st.rows:
        return [_item("bank_load", "bad", "Bank vipiskasi yuklanmagan", "Bankdan olingan Excel faylni tanlang — dastur 1C bilan solishtiradi.",
                      "bank", action="upload", button="Yuklash")], 0
    items = []
    last = max((r.posted_date or r.date) for r in st.rows)
    if (today - last).days > STATEMENT_OLD_DAYS:
        items.append(_item("bank_old", "warn", f"Bank vipiskasi {last:%d.%m.%Y} gacha", "Yangi vipiskani yuklang.",
                           "bank", action="upload", button="Yuklash"))
    waiting = [r for r in rows if r["status"] in ("new", "unchecked") and not r.get("posted") and not r.get("exported_at")]
    groups = [("bank_new", "bad", "ta to‘lov 1C ga kiritilmagan", "Tekshirib, 1C ga kiriting.", [r for r in waiting if not r.get("blockers")]),
              ("bank_diff", "bad", "ta to‘lov 1C dagidan farq qiladi", "Summa va sanani 1C bilan solishtiring.",
               [r for r in rows if r["status"] == "discrepancy"]),
              ("bank_blocked", "warn", "ta to‘lovga qaror kerak", "Har birining yonida sababi yozilgan.", [r for r in waiting if r.get("blockers")])]
    items += [_item(code, level, f"{len(g)} {title}", help, "bank", g) for code, level, title, help, g in groups if g]
    return items, sum(1 for r in rows if r["status"] == "duplicate" or r.get("posted"))


def _ehf(session, settings: dict, now: datetime) -> tuple[list[dict], int]:
    rows = session.didox
    if not rows:
        if not (settings.get("edocs_enabled") or settings.get("didox_partner_token")):
            return [], 0
        return [_item("ehf_load", "bad", "Fakturalar yuklanmagan", "Yuklash bir necha daqiqa oladi, 1C da hech narsa o‘zgarmaydi.",
                      "didox", action="load_ehf", button="Yuklash")], 0
    snap = core.snapshot(session, "didox")
    if snap["outdated"] or snap["stale"]:  # eski qoida yoki boshqa ulanish natijasi — chalg'itmaymiz
        return [_item("ehf_refresh", "bad", "Fakturalarni qayta tekshirish kerak", "Dastur yangilandi — eski natija noto‘g‘ri bo‘lishi mumkin. Bir necha daqiqa oladi.",
                      "didox", action="load_ehf", button="Yangilash")], 0
    items = []
    groups: dict[str, list[dict]] = {}
    for r in rows:
        code = services_ehf.issue_of(r)
        if code:
            groups.setdefault(code, []).append(r)
    try:
        loaded = datetime.fromisoformat(session.analyzed_with.get("didox_loaded_at") or "")
        hours = (now - loaded).total_seconds() / 3600
    except (ValueError, TypeError):
        hours = 0
    failed = session.auto.get("error") if session.auto.get("date") == now.astimezone().date().isoformat() and not session.auto.get("loaded") else ""
    if failed:
        items.append(_item("auto_failed", "warn", "Ertalabki yangilash bajarilmadi", failed, "didox", action="load_ehf", button="Yangilash"))
    elif hours > EHF_OLD_HOURS:
        n = int(hours // 24)
        items.append(_item("ehf_old", "warn", f"Fakturalar {n} kun oldin yangilangan", "Yangi fakturalar ko‘rinishi uchun yangilang.",
                           "didox", action="load_ehf", button="Yangilash"))
    items += [_item(code, level, f"{len(groups[code])} {title}", help, "didox", groups[code])
              for code, level, title, help in EHF_TASKS if code in groups]
    return items, sum(1 for r in rows if r["status"] == "duplicate" or r.get("posted"))


def build(session, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    ehf, ehf_ok = _ehf(session, core.firm_settings(session.firm_id), now)
    bank, bank_ok = _bank(session, now.astimezone().date())
    items = ehf + bank
    conflicts = sum(1 for r in db.list_rules(session.firm_id) if r.get("conflict") and not r.get("locked"))
    if conflicts:
        items.append(_item("rules", "info", f"{conflicts} ta hisob qoidasi bir-biriga zid", "To‘g‘ri schyotni tanlang.", "rules"))
    order = {"bad": 0, "warn": 1, "info": 2}
    items.sort(key=lambda i: order[i["level"]])  # barqaror: guruh ichidagi tartib saqlanadi
    return {"firm_id": session.firm_id, "items": items, "ok": {"ehf": ehf_ok, "bank": bank_ok}}
