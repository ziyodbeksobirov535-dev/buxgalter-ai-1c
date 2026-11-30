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

# Kontragent/tovar nomlari kam o'zgaradi; yangi kalitlar baribir 1C dan o'qiladi. MCP jarayoni uzoq yashaydi.
business.REF_TTL = 8 * 3600


@asynccontextmanager
async def warmup(_app):
    # Claude birinchi savol berguncha nomlar keshga olinadi: birinchi chaqiruv ~1,5 daqiqa, Claude esa kutmasligi mumkin.
    async def run():
        for f in allowed_firms():
            try: await business.build(core.Session(f'mcp_f{f["id"]}', f['id']))
            except Exception as e: logging.getLogger('buxgalter.mcp').warning('Oldindan yuklash: %s', type(e).__name__)
    task = asyncio.create_task(run())
    try: yield {}
    finally: task.cancel()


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


async def snapshot(firm_id, date_from='', date_to='', refresh=False):
    data = await business.build(session_for(firm_id), date_from, date_to, refresh)
    if data['balances'] is None and data['income'] is None:
        raise ValueError('; '.join(data['warnings']) or '1C ma’lumoti olinmadi')
    return data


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
    """Firma umumiy holati: bank/kassa, debitorlik/kreditorlik/avanslar jami, ombor qiymati va davrdagi
    foyda-zarar (savdo daromadi, tannarx, xarajat). Qoldiqlar davr oxiriga. yangilash=true — keshsiz qayta o'qish."""
    d = await snapshot(firma_id, date_from, date_to, yangilash)
    b, debts = d['balances'] or {}, (d['balances'] or {}).get('debts', [])
    totals = {SIDES[s]: round(sum(r['amount'] for r in debts if r['side'] == s), 2) for s in SIDES}
    return {'firma': d['firm']['name'], 'davr': d['period'], 'qoldiqlar_sanasi': d['as_of'],
            'bank': b.get('bank'), 'kassa': b.get('cash'), 'ombor_qiymati': b.get('stock_total'),
            'qarzlar_jami': totals, 'foyda_zarar': d['income'],
            'ogohlantirilgan_qarzlar_soni': sum(1 for r in debts if r['reasons']),
            'qarz_mezoni': d['limits'], 'toliq_emas': d['partial'], 'ogohlantirishlar': d['warnings'],
            'yangilangan': d['updated_at']}


@mcp.tool(annotations=READ_ONLY)
async def qarzlar(firma_id: int, tomoni: str = '', qidiruv: str = '', faqat_ogohlantirish: bool = False,
                  limit: int = 50) -> dict:
    """Kontragentlar bo'yicha ochiq qarz va avanslar (bugungi holat), summa bo'yicha kamayish tartibida.
    tomoni: receivable (bizga qarzdorlar), payable (biz qarzdormiz), advance_paid, advance_received yoki bo'sh.
    qidiruv: kontragent nomi yoki STIR."""
    if tomoni and tomoni not in SIDES: raise ValueError('tomoni: ' + ', '.join(SIDES))
    d = await snapshot(firma_id)
    q = qidiruv.casefold().strip()
    rows = [r for r in (d['balances'] or {}).get('debts', [])
            if (not tomoni or r['side'] == tomoni) and (not faqat_ogohlantirish or r['reasons'])
            and (not q or q in r['name'].casefold() or q in str(r['inn']))]
    limit = max(1, min(int(limit), 500))
    return {'jami_soni': len(rows), 'jami_summa': round(sum(r['amount'] for r in rows), 2),
            'qatorlar': [debt_row(r) for r in rows[:limit]], 'qisqartirildi': len(rows) > limit,
            'ogohlantirishlar': d['warnings']}


@mcp.tool(annotations=READ_ONLY)
async def ombor(firma_id: int, qidiruv: str = '', limit: int = 50) -> dict:
    """Ombordagi tovar va materiallar qoldig'i (bugungi holat): nomi, MXIK, miqdor, birlik, hisobdagi qiymat."""
    d = await snapshot(firma_id)
    q = qidiruv.casefold().strip()
    rows = [r for r in (d['balances'] or {}).get('stock', [])
            if not q or q in r['name'].casefold() or q in str(r.get('ikpu') or '')]
    limit = max(1, min(int(limit), 500))
    return {'jami_soni': len(rows), 'jami_qiymat': round(sum(r['amount'] for r in rows), 2),
            'qatorlar': [{'tovar': r['name'], 'mxik': r.get('ikpu'), 'miqdor': r['qty'], 'birlik': r.get('unit'),
                          'qiymat': r['amount'], 'schyot': r['code']} for r in rows[:limit]],
            'qisqartirildi': len(rows) > limit}


@mcp.tool(annotations=READ_ONLY)
async def hujjatlar(firma_id: int, turi: str, date_from: str = '', date_to: str = '', qidiruv: str = '',
                    sahifa: int = 1) -> dict:
    """Davrdagi 1C hujjatlari ro'yxati (50 tadan, yangisi birinchi). turi: sotuv, xarid, bank_kirim, bank_chiqim,
    kassa_kirim, kassa_chiqim, kirim_faktura, chiqim_faktura. qidiruv: raqam, kontragent yoki STIR."""
    return await business.documents(session_for(firma_id), turi, date_from, date_to, max(1, int(sahifa)), qidiruv)


@mcp.tool(annotations=READ_ONLY)
async def hujjat(firma_id: int, turi: str, hujjat_id: str) -> dict:
    """Bitta hujjat tafsiloti: tovar qatorlari (nomi, MXIK, miqdor, summa, QQS) va to'lov maqsadi.
    hujjat_id — hujjatlar natijasidagi id."""
    return await business.document(session_for(firma_id), turi, hujjat_id)


if __name__ == '__main__':
    db.init()
    mcp.run()
