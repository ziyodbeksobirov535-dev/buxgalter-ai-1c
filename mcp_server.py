"""BUXGALTER AI — Claude (Desktop/Code) uchun MCP server: 1C dan real vaqtda FAQAT O'QISH.

Ishga tushirish (stdio): .venv/bin/python mcp_server.py
Firma egasi dashboardidagi tayyor o'qish yo'lidan foydalanadi (services_business): tashkilot STIR/GUID
tekshiruvi, faqat GET. 1C ulanish ma'lumotlari Claude'ga berilmaydi, yozish qulfi (WRITES_ENABLED) o'zgarmaydi.
Ruxsat etilgan firmalar: BUXGALTER_MCP_FIRMS="2,5" (bo'sh bo'lsa — barcha faol firmalar).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import os
import sys

# stdio protokoli stdout'da: loglar faqat stderr'ga.
logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

import core  # noqa: E402
import db  # noqa: E402
import services_business as business  # noqa: E402

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
SIDES = {'receivable': 'Bizga to‘lanadigan (debitorlik)', 'payable': 'Biz to‘laydigan (kreditorlik)',
         'advance_paid': 'Berilgan avans', 'advance_received': 'Olingan avans',
         'unclassified_debit': 'Tasniflanmagan debet', 'unclassified_credit': 'Tasniflanmagan kredit'}

REFRESH_EVERY = 300
# To'liq o'qish 1C da 15–80 s davom etadi, Claude esa ~60 s kutadi: vositalar fonda yangilangan oxirgi natijani beradi.
LAST: dict[int, dict] = {}
STATE = {'running': False, 'wake': None, 'ready': {}}


async def refresh_firm(firm_id):
    data = await business.build(core.Session(f'mcp_f{firm_id}', firm_id), refresh=True)
    if data['balances'] is not None:
        LAST[firm_id] = data
    STATE['ready'].setdefault(firm_id, asyncio.Event()).set()


@asynccontextmanager
async def warmup(_app):
    # Server ishga tushishi bilan va keyin har 5 daqiqada firmalar fonda o'qiladi (faqat GET, ketma-ket).
    STATE['wake'] = asyncio.Event()
    async def run():
        while True:
            for f in allowed_firms():
                try: await refresh_firm(f['id'])
                except Exception as e: logging.getLogger('buxgalter.mcp').warning('Fonda yangilash: %s', type(e).__name__)
            try: await asyncio.wait_for(STATE['wake'].wait(), REFRESH_EVERY)
            except asyncio.TimeoutError: pass
            STATE['wake'].clear()
    STATE['running'] = True
    task = asyncio.create_task(run())
    try: yield {}
    finally:
        STATE['running'] = False
        task.cancel()


mcp = FastMCP('buxgalter-1c', lifespan=warmup, instructions=(
    "O'zbekiston 1C:Buxgalteriya 3.0 dan real vaqtda faqat o'qish. Avval firmalar_royxati bilan firma_id ni oling. "
    "Summalar so'mda. Sana YYYY-MM-DD; bo'sh bo'lsa joriy oy. Qarz yoshi hujjat kesimi bo'lmasa FIFO taxmini. "
    "Hech qanday hujjat yaratilmaydi yoki o'zgartirilmaydi."))


def allowed_firms() -> list[dict]:
    raw = os.getenv('BUXGALTER_MCP_FIRMS', '').strip()
    ids = {int(x) for x in raw.replace(' ', '').split(',') if x.isdigit()} if raw else None
    return [f for f in db.list_firms() if ids is None or f['id'] in ids]


def session_for(firm_id: int) -> core.Session:
    if not any(f['id'] == firm_id for f in allowed_firms()):
        raise ValueError('Firma topilmadi yoki MCP uchun ruxsat berilmagan. firmalar_royxati ni chaqiring.')
    # Vaqtinchalik sessiya: web/Telegram sessiyalariga tegilmaydi va diskka saqlanmaydi.
    return core.Session(f'mcp_f{firm_id}', firm_id)


async def snapshot(firm_id):
    session = session_for(firm_id)
    if firm_id in LAST: return LAST[firm_id]
    if STATE['running']:
        try: await asyncio.wait_for(STATE['ready'].setdefault(firm_id, asyncio.Event()).wait(), 40)
        except asyncio.TimeoutError: pass
        if firm_id in LAST: return LAST[firm_id]
        raise ValueError('1C dan ma’lumot hali yuklanmoqda (birinchi o‘qish ~1,5 daqiqa). Bir daqiqadan keyin qayta so‘rang.')
    data = await business.build(session)
    if data['balances'] is None:
        raise ValueError('; '.join(data['warnings']) or '1C ma’lumoti olinmadi')
    return data


async def wait_free(firm_id, seconds=45):
    # Fonda yangilash 1C qulfini ushlab turgan bo'lsa, Claude'ning ~60 s chegarasidan oldin aniq javob beramiz.
    lock = business.LOCKS.get(firm_id)
    for _ in range(int(seconds * 4)):
        if not lock or not lock.locked(): return
        await asyncio.sleep(0.25)
    raise ValueError('1C hozir fonda yangilanmoqda (bir vaqtda bitta so‘rov). Bir daqiqadan keyin qayta so‘rang.')


def norm(text):
    # Kirill/lotin «х/x», bo'shliq va registr farqi qidiruvga xalaqit bermasin.
    return str(text or '').casefold().replace('х', 'x').replace(' ', '')


def matches(q, *values):
    return not q or any(q in norm(v) for v in values)


def debt_row(r):
    return {'kontragent': r['name'], 'stir': r['inn'], 'tomoni': SIDES.get(r['side'], r['side']), 'schyot': r['account'],
            'summa': r['amount'], 'eng_eski_kun': r['oldest_days'], 'yoshi_180dan_kop': bool(r.get('age_beyond')),
            'eski_qism': r['old_amount'], 'yosh_usuli': 'FIFO' if r.get('age_method') == 'fifo' else 'hujjat',
            'ogohlantirish': r['reasons']}


@mcp.tool(annotations=READ_ONLY)
async def firmalar_royxati() -> list[dict]:
    """Ulanish mumkin bo'lgan firmalar: id, nomi, STIR."""
    return [{'firma_id': f['id'], 'nomi': f['name'], 'stir': f.get('inn') or ''} for f in allowed_firms()]


@mcp.tool(annotations=READ_ONLY)
async def biznes_holati(firma_id: int, date_from: str = '', date_to: str = '', yangilash: bool = False) -> dict:
    """Firma umumiy holati: bank/kassa, debitorlik/kreditorlik/avanslar jami, ombor qiymati (bugungi qoldiq) va
    tanlangan davrdagi foyda-zarar (savdo daromadi, tannarx, xarajat). Ma'lumot fonda har 5 daqiqada yangilanadi,
    'malumot_vaqti' ga qarang. yangilash=true — fonda darhol qayta o'qishni boshlaydi."""
    d = await snapshot(firma_id)
    if yangilash and STATE['wake']: STATE['wake'].set()
    a, b = business.period(date_from, date_to)
    income = d['income']
    if [a.isoformat(), b.isoformat()] != [d['period']['from'], d['period']['to']]:
        await wait_free(firma_id)
        income = (await business.income_only(session_for(firma_id), a.isoformat(), b.isoformat()))['income']
    bal, debts = d['balances'] or {}, (d['balances'] or {}).get('debts', [])
    totals = {SIDES[s]: round(sum(r['amount'] for r in debts if r['side'] == s), 2) for s in SIDES}
    return {'firma': d['firm']['name'], 'foyda_davri': {'from': a.isoformat(), 'to': b.isoformat()},
            'qoldiqlar_sanasi': d['as_of'], 'bank': bal.get('bank'), 'kassa': bal.get('cash'),
            'ombor_qiymati': bal.get('stock_total'), 'qarzlar_jami': totals, 'foyda_zarar': income,
            'ogohlantirilgan_qarzlar_soni': sum(1 for r in debts if r['reasons']),
            'qarz_mezoni': d['limits'], 'toliq_emas': d['partial'], 'ogohlantirishlar': d['warnings'],
            'malumot_vaqti': d['attempted_at'], 'yangilash_boshlandi': bool(yangilash and STATE['running'])}


@mcp.tool(annotations=READ_ONLY)
async def qarzlar(firma_id: int, tomoni: str = '', qidiruv: str = '', faqat_ogohlantirish: bool = False,
                  limit: int = 50) -> dict:
    """Kontragentlar bo'yicha ochiq qarz va avanslar (bugungi holat), summa bo'yicha kamayish tartibida.
    tomoni: receivable (bizga qarzdorlar), payable (biz qarzdormiz), advance_paid, advance_received yoki bo'sh.
    qidiruv: kontragent nomi yoki STIR."""
    if tomoni and tomoni not in SIDES: raise ValueError('tomoni: ' + ', '.join(SIDES))
    d = await snapshot(firma_id)
    q = norm(qidiruv)
    rows = [r for r in (d['balances'] or {}).get('debts', [])
            if (not tomoni or r['side'] == tomoni) and (not faqat_ogohlantirish or r['reasons'])
            and matches(q, r['name'], r['inn'])]
    limit = max(1, min(int(limit), 500))
    return {'jami_soni': len(rows), 'jami_summa': round(sum(r['amount'] for r in rows), 2),
            'qatorlar': [debt_row(r) for r in rows[:limit]], 'qisqartirildi': len(rows) > limit,
            'ogohlantirishlar': d['warnings'], 'malumot_vaqti': d['attempted_at']}


@mcp.tool(annotations=READ_ONLY)
async def ombor(firma_id: int, qidiruv: str = '', limit: int = 50) -> dict:
    """Ombordagi tovar va materiallar qoldig'i (bugungi holat): nomi, MXIK, miqdor, birlik, hisobdagi qiymat."""
    d = await snapshot(firma_id)
    q = norm(qidiruv)
    rows = [r for r in (d['balances'] or {}).get('stock', []) if matches(q, r['name'], r.get('ikpu'))]
    limit = max(1, min(int(limit), 500))
    return {'jami_soni': len(rows), 'jami_qiymat': round(sum(r['amount'] for r in rows), 2),
            'qatorlar': [{'tovar': r['name'], 'mxik': r.get('ikpu'), 'miqdor': r['qty'], 'birlik': r.get('unit'),
                          'qiymat': r['amount'], 'schyot': r['code']} for r in rows[:limit]],
            'qisqartirildi': len(rows) > limit, 'malumot_vaqti': d['attempted_at']}


@mcp.tool(annotations=READ_ONLY)
async def tovar_kartochkasi(firma_id: int, tovar: str, date_from: str = '', date_to: str = '') -> dict:
    """Tovar kartochkasi (oborot): davr boshi va oxiridagi qoldiq, har bir kirim/chiqim — sana, hujjat turi va raqami,
    kontragent, miqdor, hisobdagi summa (sotuvda tannarx) va hujjatdagi summa (sotuv/xarid narxi). tovar: nomi yoki uning
    qismi; bir nechta tovar topilsa variantlar qaytadi — aniq nom bilan qayta chaqiring. Bo'sh sana — joriy oy."""
    session = session_for(firma_id)
    await wait_free(firma_id)
    return await business.item_movements(session, tovar, date_from, date_to)


@mcp.tool(annotations=READ_ONLY)
async def hujjatlar(firma_id: int, turi: str, date_from: str = '', date_to: str = '', qidiruv: str = '',
                    sahifa: int = 1) -> dict:
    """Davrdagi 1C hujjatlari ro'yxati (50 tadan, yangisi birinchi). turi: sotuv, xarid, bank_kirim, bank_chiqim,
    kassa_kirim, kassa_chiqim, kirim_faktura, chiqim_faktura. qidiruv: raqam, kontragent yoki STIR."""
    session = session_for(firma_id)
    await wait_free(firma_id)
    return await business.documents(session, turi, date_from, date_to, max(1, int(sahifa)), qidiruv)


@mcp.tool(annotations=READ_ONLY)
async def hujjat(firma_id: int, turi: str, hujjat_id: str) -> dict:
    """Bitta hujjat tafsiloti: tovar qatorlari (nomi, MXIK, miqdor, summa, QQS) va to'lov maqsadi.
    hujjat_id — hujjatlar natijasidagi id."""
    session = session_for(firma_id)
    await wait_free(firma_id)
    return await business.document(session, turi, hujjat_id)


if __name__ == '__main__':
    # Kontragent/tovar nomlari kam o'zgaradi; yangi kalitlar baribir 1C dan o'qiladi. MCP jarayoni uzoq yashaydi.
    business.REF_TTL = 8 * 3600
    business.FIFO_TTL = 3600
    db.init()
    mcp.run()
