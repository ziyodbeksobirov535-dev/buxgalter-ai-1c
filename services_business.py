"""Firma egasi uchun tashkilotga chegaralangan, ketma-ket 1C o'qishi."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
import math
import re
import time as clock
import uuid
from urllib.parse import quote
from zoneinfo import ZoneInfo

import core
import db
from services_1c import (Cast, Cond, DT, Guid, ODataError, OfflineOData, E_ACCOUNTS, E_COUNTERPARTY, E_NOMENCLATURE,
                         E_REGISTER, E_REGISTER_ROWS, OneCService, encode_query, render_filter)
from services_insight import DOC_TYPES

TZ = ZoneInfo('Asia/Tashkent')
LOCKS = {}
CACHE = {}
SUCCESS = {}
REFS = {}
REF_TTL = 1800
CACHE_TTL = 60
# FIFO uchun 180 kunlik provodkalar o'qishi ~1 daqiqa: o'tgan provodkalar kam o'zgaradi.
FIFO_TTL = 900
# Kam o'zgaradigan kataloglar: har 5 daqiqalik yangilanishda yuzlab GET qayta yuborilmasin.
STATIC = {E_ACCOUNTS, E_COUNTERPARTY, E_NOMENCLATURE, 'Catalog_КлассификаторЕдиницИзмерения'}
PAGE = 500
AGE_WINDOW = 180
LIMIT = 20000


def period(start='', end=''):
    today = datetime.now(TZ).date()
    try:
        a, b = date.fromisoformat(start) if start else today.replace(day=1), date.fromisoformat(end) if end else today
    except (ValueError, TypeError):
        raise ValueError('Sana YYYY-MM-DD formatida bo‘lsin') from None
    # Davr oxiri kelajakda bo'lsa (masalan butun yil tanlansa) — bugungi kungacha olinadi.
    b = min(b, today)
    if a > b or a.year < 2000:
        raise ValueError('Davr boshi oxiridan keyin yoki kelajakda bo‘lmasin')
    return a, b


def amount(value):
    if value is None or isinstance(value, bool): raise ValueError('1C summa/miqdor rekviziti olinmagan')
    try:n = float(value)
    except (TypeError,ValueError,OverflowError):raise ValueError('1C sonli rekviziti noto‘g‘ri') from None
    if not math.isfinite(n): raise ValueError('1C sonli rekviziti noto‘g‘ri')
    return n


def explain(error):
    # Tarmoq xatosida ulanish URLi/loginini egasi paneliga chiqarish shart emas.
    return '1C ma’lumoti olinmadi. Buxgalter ulanish va OData ruxsatlarini tekshirsin.' if isinstance(error,ODataError) else str(error)


def onec_for(firm_id):
    service=core.get_onec(firm_id)
    if service.mode=='demo' and not db.firm_settings(firm_id)['onec_demo_mode']:
        return OneCService(OfflineOData('Jonli 1C ulanishi sozlanmagan'))
    return service


def shared_refs(firm_id):
    key = (firm_id, core.onec_fingerprint(firm_id))
    hit = REFS.get(key)
    if not hit or clock.monotonic() - hit[0] > REF_TTL:
        if len(REFS) > 20: REFS.clear()
        hit = REFS[key] = (clock.monotonic(), {})
    return hit[1]


class Reader:
    def __init__(self, onec, expected, shared=None):
        self.onec, self.expected, self.org, self.meta = onec, str(expected), None, None
        self.refs, self.shared = {}, {} if shared is None else shared

    async def ready(self):
        if self.onec.mode == 'demo': return
        if self.onec.mode != 'live': raise ValueError('Jonli 1C ulanishi sozlanmagan')
        self.meta = await self.onec._metadata()
        self.org = await self.onec.organization()
        if not self.org or not self.expected or str(self.org.get('ИНН') or self.org.get('ПИНФЛ') or '') != self.expected:
            raise ValueError('1C tashkiloti STIRi tasdiqlanmadi')
        try: uuid.UUID(self.org.get('Ref_Key') or '')
        except (ValueError,TypeError): raise ValueError('1C tashkiloti GUIDi tasdiqlanmadi') from None

    def check_org(self, rows):
        if self.onec.mode == 'live' and any(r.get('Организация_Key') != self.org['Ref_Key'] for r in rows):
            raise ValueError('1C javobidagi tashkilot chegarasi tasdiqlanmadi')

    async def ref(self, entity, key):
        if not key: return {}
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',str(key)): raise ValueError('1C identifikatori noto‘g‘ri')
        pair = (entity, key)
        if pair in self.shared: return self.shared[pair]
        if pair not in self.refs:
            self.refs[pair] = await self.onec.t.get(entity, key) or {}
            if entity in STATIC and self.refs[pair]: self.shared[pair] = self.refs[pair]
        return self.refs[pair]

    async def code(self, key):
        rec = await self.ref(E_ACCOUNTS, key)
        value = re.sub(r'\D', '', str(rec.get('Code') or ''))
        if not value: raise ValueError('1C schyot kodi aniqlanmadi')
        return value

    async def rows(self, entity, conds, order='Ref_Key'):
        if self.onec.mode == 'live':
            if entity not in self.meta['sets']: raise ValueError('1C obyekti nashr qilinmagan: ' + entity)
            props = await self.onec.entity_props(entity)
            if not props or 'Организация_Key' not in props['header']:
                raise ValueError('Obyektning tashkilot rekviziti tasdiqlanmadi: ' + entity)
            conds = [*conds, Cond('Организация_Key', 'eq', Guid(self.org['Ref_Key']))]
        result, seen = [], set()
        for skip in range(0, LIMIT, PAGE):
            chunk = await self.onec.t.query(entity, conds, top=PAGE, skip=skip, orderby=order)
            self.check_org(chunk)
            for row in chunk:
                signature = repr(sorted(row.items()))
                if signature in seen: raise ValueError('1C sahifalashida takroriy yozuv; natija to‘liq emas')
                seen.add(signature)
            result.extend(chunk)
            if len(chunk) < PAGE: return result
        raise ValueError('1C o‘qish chegarasi oshdi; davrni kichraytiring')

    async def balances(self, at):
        if self.onec.mode == 'demo':
            result = []
            for code, rows in self.onec.t.db.get('_balances', {}).items():
                result.extend(dict(r, _code=code.replace('.', '')) for r in rows)
            return result
        if E_REGISTER not in self.meta['sets']: raise ValueError('1C qoldiq registri nashr qilinmagan')
        from services_1c import render_filter
        path = quote(f"{E_REGISTER}/Balance(Period=datetime'{at:%Y-%m-%dT%H:%M:%S}')", safe="(),='/")
        result, seen = [], set()
        for skip in range(0, LIMIT, PAGE):
            params = {'$format': 'json', '$filter': render_filter([Cond('Организация_Key', 'eq', Guid(self.org['Ref_Key']))]),
                      '$top': str(PAGE), '$skip': str(skip), '$orderby': 'Account_Key,ExtDimension1'}
            body = await self.onec.t._request('GET', path + '?' + encode_query(params))
            chunk = body.get('value')
            if not isinstance(chunk, list): raise ValueError('1C qoldiq javobi noto‘g‘ri')
            self.check_org(chunk)
            for row in chunk:
                signature = repr(sorted(row.items()))
                if signature in seen: raise ValueError('1C qoldiqlari sahifalashda takrorlandi')
                seen.add(signature)
                row['_code'] = await self.code(row.get('Account_Key'))
            result.extend(chunk)
            if len(chunk) < PAGE: return result
        raise ValueError('1C qoldiqlari to‘liq olinmadi — o‘qish chegarasi')

    async def increases(self, account_key, column, start, end):
        # Субконто bilan provodkalar: qarzni oshirgan tomon (40 — Dr, 60 — Cr) bo'yicha.
        path = quote(f"{E_REGISTER}/RecordsWithExtDimensions(StartPeriod=datetime'{start:%Y-%m-%dT%H:%M:%S}',"
                     f"EndPeriod=datetime'{end:%Y-%m-%dT%H:%M:%S}')", safe="(),='/")
        conds = [Cond('Account' + column + '_Key', 'eq', Guid(account_key)), Cond('Организация_Key', 'eq', Guid(self.org['Ref_Key']))]
        result, seen = [], set()
        for skip in range(0, LIMIT, PAGE):
            params = {'$format': 'json', '$filter': render_filter(conds), '$top': str(PAGE), '$skip': str(skip),
                      '$orderby': 'Period,Recorder,LineNumber'}
            body = await self.onec.t._request('GET', path + '?' + encode_query(params))
            chunk = body.get('value')
            if not isinstance(chunk, list): raise ValueError('1C provodkalar javobi noto‘g‘ri')
            self.check_org(chunk)
            for row in chunk:
                signature = repr(sorted(row.items()))
                if signature in seen: raise ValueError('1C provodkalari sahifalashda takrorlandi')
                seen.add(signature)
                if row.get('Account' + column + '_Key') != account_key: raise ValueError('1C provodka filtri tasdiqlanmadi')
                if row.get('Active') is False: continue
                cp = next((row.get(f'ExtDimension{column}{i}') for i in (1, 2, 3)
                           if str(row.get(f'ExtDimension{column}{i}_Type') or '').split('.')[-1] == E_COUNTERPARTY), None)
                try: d = date.fromisoformat(str(row.get('Period'))[:10])
                except ValueError: raise ValueError('Provodka sanasi aniqlanmadi') from None
                if cp: result.append((cp, d, amount(row.get('Сумма'))))
            if len(chunk) < PAGE: return result
        raise ValueError('1C provodkalari to‘liq olinmadi — o‘qish chegarasi')

    async def ledger(self, start, end):
        if self.onec.mode == 'demo':
            # Faqat demo transportining maxsus sun'iy provodkalari.
            from demo_data import BUSINESS_POSTINGS
            return deepcopy([r for r in BUSINESS_POSTINGS if start.isoformat() <= r['date'] <= end.isoformat()])
        # Dt/Kt juftliklari bo'yicha tayyor aylanma: $select faqat schyotlar — 1C субконто bo'yicha bo'lmaydi,
        # natija bir necha o'nlab qator va bitta so'rovda to'liq keladi (provodkalarni sahifalab o'qish shart emas).
        path = quote(f"{E_REGISTER}/DrCrTurnovers(StartPeriod=datetime'{datetime.combine(start, time.min):%Y-%m-%dT%H:%M:%S}',"
                     f"EndPeriod=datetime'{datetime.combine(end, time(23, 59, 59)):%Y-%m-%dT%H:%M:%S}')", safe="(),='/")
        params = {'$format': 'json', '$filter': render_filter([Cond('Организация_Key', 'eq', Guid(self.org['Ref_Key']))]),
                  '$select': 'AccountDr_Key,AccountCr_Key,СуммаTurnover,Организация_Key'}
        body = await self.onec.t._request('GET', path + '?' + encode_query(params))
        records = body.get('value')
        if not isinstance(records, list): raise ValueError('1C aylanma javobi noto‘g‘ri')
        if len(records) > LIMIT: raise ValueError('1C o‘qish chegarasi oshdi; davrni kichraytiring')
        self.check_org(records)
        result = []
        for r in records:
            result.append({'dt': await self.code(r.get('AccountDr_Key')), 'kt': await self.code(r.get('AccountCr_Key')),
                           'amount': amount(r.get('СуммаTurnover'))})
        return result

    async def document(self, kind, key):
        entity = DOC_TYPES.get(kind)
        if not entity or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', key): raise ValueError('Hujjat turi yoki ID noto‘g‘ri')
        # GETdan oldin ham obyektning tashkilot chegarasi tekshiriladi.
        if self.onec.mode == 'live':
            props = await self.onec.entity_props(entity)
            if not props or 'Организация_Key' not in props['header']: raise ValueError('Tashkilot rekviziti yo‘q')
        rec = await self.ref(entity, key)
        if not rec: raise KeyError(key)
        self.check_org([rec])
        if rec.get('Ref_Key')!=key:raise ValueError('1C hujjat identifikatori mos emas')
        return await self.brief(kind, rec, detailed=True)

    async def brief(self, kind, rec, detailed=False):
        cp = await self.ref(E_COUNTERPARTY, OneCService.counterparty_of(rec))
        out = {'id': rec['Ref_Key'], 'kind': kind, 'number': rec.get('Number') or '',
               'date': str(rec.get('Date') or '')[:10], 'amount': None, 'posted': rec.get('Posted'),
               'deleted': rec.get('DeletionMark'), 'counterparty': cp.get('Description') or '',
               'inn': cp.get('ИНН') or cp.get('ПИНФЛ') or '', 'source_number': rec.get('НомерВходящегоДокумента') or ''}
        if rec.get('СуммаДокумента') is not None: out['amount'] = amount(rec['СуммаДокумента'])
        if detailed:
            out['items'] = []
            for line in (rec.get('Товары') or []) + (rec.get('Услуги') or []):
                p = await self.ref(E_NOMENCLATURE, line.get('Номенклатура_Key'))
                out['items'].append({'name': p.get('Description') or line.get('Содержание') or '',
                     'ikpu': p.get('КодИКПУ') or p.get('КодИзКлассификатора'),
                     **{k: amount(line[v]) if line.get(v) is not None else None for k,v in
                        [('qty','Количество'),('amount','Сумма'),('vat','СуммаНДС')]}})
            out['purpose'] = str(rec.get('НазначениеПлатежа') or '')[:1000]
        return out


def income(ledger):
    values = {'revenue': 0., 'cost': 0., 'expenses': 0., 'other_income': 0.}
    for row in ledger:
        dt, kt, value = row['dt'], row['kt'], amount(row['amount'])
        # Oy/yil yopilishining 99xx bilan o'tkazmalari operatsion natijani yo'qotmasin.
        if dt.startswith('99') or kt.startswith('99'): continue
        for code, sign in ((dt, -1), (kt, 1)):
            if code.startswith('90'): values['revenue'] += sign * value
            elif code.startswith(('93', '95')): values['other_income'] += sign * value
            elif code.startswith('91'): values['cost'] -= sign * value
            elif code.startswith(('94', '96', '98')): values['expenses'] -= sign * value
    values['profit'] = values['revenue'] + values['other_income'] - values['cost'] - values['expenses']
    return {k: round(v, 2) for k,v in values.items()}


def fifo_split(balance, moves, end, limit):
    # Qoldiqni eng yangi oshirishlardan eskisiga qarab yopamiz: to'lovlar eng eski qarzni yopadi deb olinadi.
    remaining, old, oldest = balance, 0., None
    for d, value in sorted(moves, reverse=True):
        if remaining <= .005: break
        if value < 0: remaining -= value; continue
        take = min(value, remaining)
        remaining -= take
        oldest = d
        if (end - d).days >= limit: old += take
    beyond = remaining > .005
    if beyond: old += remaining
    return old, (AGE_WINDOW if beyond else (end - oldest).days if oldest else None), beyond


async def fifo_age(reader, debt, accounts, end, limits):
    # Hujjat kesimi yo'q hisob-kitoblarda qarz yoshi kontragent provodkalaridan FIFO bilan topiladi.
    todo = [e for e in debt.values() if e['side'] in ('receivable', 'payable') and e['unknown_amount'] > .005]
    if not todo or reader.onec.mode != 'live': return
    start = datetime.combine(end - timedelta(days=AGE_WINDOW), time.min)
    moves = {}
    for side, column in (('receivable', 'Dr'), ('payable', 'Cr')):
        if not any(e['side'] == side for e in todo): continue
        for key in sorted(k for k in accounts.get(side, ()) if k):
            cache_key = ('fifo', key, column, start.date(), end)
            hit = reader.shared.get(cache_key)
            if hit and clock.monotonic() - hit[0] < FIFO_TTL: rows = hit[1]
            else:
                rows = await reader.increases(key, column, start, datetime.combine(end, time(23, 59, 59)))
                reader.shared[cache_key] = (clock.monotonic(), rows)
            for cp, d, value in rows:
                moves.setdefault((side, cp), []).append((d, value))
    for e in todo:
        old, days, beyond = fifo_split(e['unknown_amount'], moves.get((e['side'], e['counterparty_id']), []), end,
                                       limits['debt_age_days'])
        e['old_amount'] += old
        e['oldest_days'] = max(e['oldest_days'] or 0, days) if days is not None else e['oldest_days']
        e['age_beyond'] = beyond
        e['age_method'] = 'fifo'
        e['unknown_amount'] = 0.


async def balance_summary(reader, rows, end, limits):
    cash, bank, stock, debt, fifo = 0., 0., {}, {}, {}
    warnings = []
    for r in rows:
        code, value = r['_code'], amount(r.get('СуммаBalance'))
        if code.startswith('50'): cash += value
        elif code.startswith(('51','52','55')): bank += value
        dims = [(str(r.get('ExtDimension'+str(i)+'_Type') or '').split('.')[-1], r.get('ExtDimension'+str(i))) for i in (1,2,3)]
        if code.startswith(('10', '28', '29')):
            key = next((k for t,k in dims if t == E_NOMENCLATURE), None)
            if not key:
                warnings.append('Ayrim ombor qoldiqlarida tovar kesimi aniqlanmadi.'); continue
            item = stock.setdefault((code,key), {'code': code, 'id': key, 'amount':0., 'qty':0.})
            item['amount'] += value
            qty = r.get('КоличествоBalance')
            if qty is None: item['qty'] = None
            elif item['qty'] is not None: item['qty'] += amount(qty)
        side = next((s for prefix,s in [('40','receivable'),('60','payable'),('43','advance_paid'),('63','advance_received')] if code.startswith(prefix)), None)
        if not side: continue
        cp = next((k for t,k in dims if t == E_COUNTERPARTY), None)
        sign = -1 if side in ('payable','advance_received') else 1
        if abs(value) <= .005: continue
        reversed_balance = value * sign < 0
        if reversed_balance:
            side = 'unclassified_credit' if value < 0 else 'unclassified_debit'
            sign = -1 if value < 0 else 1
        if not cp:
            warnings.append('Ayrim qarz qoldiqlarida kontragent kesimi aniqlanmadi.'); continue
        entry = debt.setdefault((side,cp,code if reversed_balance else ''),
            {'id':cp+'-'+code if reversed_balance else cp, 'counterparty_id':cp, 'account':code,
             'side':side, 'amount':0., 'old_amount':0., 'oldest_days':None, 'unknown_amount':0.})
        entry['amount'] += value * sign
        if not reversed_balance: fifo.setdefault(side, set()).add(r.get('Account_Key'))
        doc = next(((t,k) for t,k in dims if t in DOC_TYPES.values()), None)
        days = None
        if doc:
            rec = await reader.ref(*doc)
            if rec: reader.check_org([rec])
            try:
                dt = date.fromisoformat(str(rec.get('Date'))[:10])
                if dt <= end: days = (end-dt).days
            except ValueError: pass
        if days is None: entry['unknown_amount'] += value * sign
        else:
            entry['oldest_days'] = max(entry['oldest_days'] or 0, days)
            if days >= limits['debt_age_days']: entry['old_amount'] += value * sign
    try: await fifo_age(reader, debt, fifo, end, limits)
    except (ODataError, ValueError) as error:
        warnings.append('Qarz yoshi FIFO bo‘yicha hisoblanmadi: ' + explain(error))
    for item in stock.values():
        rec = await reader.ref(E_NOMENCLATURE, item['id'])
        item.update(name=rec.get('Description') or 'Nomi olinmagan', ikpu=rec.get('КодИКПУ') or rec.get('КодИзКлассификатора') or '')
        unit=await reader.ref('Catalog_КлассификаторЕдиницИзмерения',rec.get('ЕдиницаИзмерения_Key'))
        item['unit']=unit.get('Description') or rec.get('ЕдиницаИзмерения') or ''
        item['amount'] = round(item['amount'],2)
    for item in debt.values():
        cp = await reader.ref(E_COUNTERPARTY, item['counterparty_id'])
        item.update(name=cp.get('Description') or 'Nomi olinmagan', inn=cp.get('ИНН') or cp.get('ПИНФЛ') or '')
        for key in ('amount','old_amount','unknown_amount'): item[key] = round(item[key],2)
        item['reasons'] = []
        if item['side'] in ('receivable','payable'):
            if item['old_amount'] > .005: item['reasons'].append('Qarz yoshi ' + str(int(limits['debt_age_days'])) + ' kunga yetgan')
            if item['amount'] > limits['debt_large_amount']: item['reasons'].append('Yirik qarz chegarasidan oshgan')
    return {'bank':round(bank,2), 'cash':round(cash,2),
            'stock': sorted(stock.values(),key=lambda r:-r['amount']),
            'stock_total':None if any('ombor' in w for w in warnings) else round(sum(x['amount'] for x in stock.values()),2),
            'debts_complete': not any('qarz' in w for w in warnings),
            'debts': sorted(debt.values(),key=lambda r:-r['amount']), 'warnings':list(dict.fromkeys(warnings))}


async def build(session, start='', end='', refresh=False):
    a,b = period(start,end)
    settings = db.firm_settings(session.firm_id)
    # Kesh faqat shu firma va shu ulanish uchun; har bir HTTP so'rovda kirish qayta tekshiriladi.
    key = (session.firm_id, core.onec_fingerprint(session.firm_id), a.isoformat(), b.isoformat(),
           settings['debt_age_days'],settings['debt_large_amount'])
    async with LOCKS.setdefault(session.firm_id, asyncio.Lock()):
        hit = CACHE.get(key)
        if not refresh and hit and clock.monotonic()-hit[0] < CACHE_TTL: return deepcopy(hit[1])
        onec = onec_for(session.firm_id)
        reader = Reader(onec, settings['inn'], shared_refs(session.firm_id))
        out = {'firm': {'id':session.firm_id,'name':settings['name'],'inn':settings['inn']},
               'period':{'from':a.isoformat(),'to':b.isoformat()}, 'as_of':b.isoformat(), 'source':onec.mode,
               'limits':{k:settings[k] for k in db.DEBT_LIMITS}, 'warnings':[], 'balances':None, 'income':None,
               'updated_at':SUCCESS.get(key), 'attempted_at':datetime.now(timezone.utc).isoformat(), 'partial':True}
        try:
            await reader.ready()
        except (ODataError,ValueError) as error:
            out['warnings'].append(explain(error))
            return out
        try:
            data = await reader.balances(datetime.combine(b,time(23,59,59)))
            out['balances'] = await balance_summary(reader,data,b,out['limits'])
            out['warnings'].extend(out['balances'].pop('warnings'))
        except (ODataError,ValueError) as error:
            out['warnings'].append('Qoldiqlar: '+explain(error))
        try:
            out['income'] = income(await reader.ledger(a,b))
        except (ODataError,ValueError) as error:
            out['warnings'].append('Foyda/zarar: '+explain(error))
        if out['balances'] is not None and out['income'] is not None and not out['warnings']:
            out['updated_at'] = out['attempted_at']
            if len(SUCCESS)>100:SUCCESS.clear()
            SUCCESS[key]=out['updated_at']
        out['partial'] = bool(out['warnings']) or out['balances'] is None or out['income'] is None
        # Natija har safar manba va davrga bog'langan; eski to'liq natija xatoda yashirin qaytarilmaydi.
        if len(CACHE) > 100: CACHE.clear()
        CACHE[key] = clock.monotonic(),deepcopy(out)
        return out


STOCK_PREFIXES = ('10', '28', '29')
DOC_KIND = {v: k for k, v in DOC_TYPES.items()}


def _norm(text):
    return str(text or '').casefold().replace('х', 'x').replace(' ', '')


async def _item_rows(reader, path, flt):
    params = {'$format': 'json', '$filter': render_filter(flt)}
    body = await reader.onec.t._request('GET', path + '?' + encode_query(params))
    rows = body.get('value')
    if not isinstance(rows, list): raise ValueError('1C javobi noto‘g‘ri')
    if len(rows) > LIMIT: raise ValueError('1C o‘qish chegarasi oshdi; davrni kichraytiring')
    reader.check_org(rows)
    return rows


async def find_items(reader, query):
    # Nomenklatura nomi bo'yicha (kirill/lotin «х/x» ikkala yozuvi ham sinaladi); guruhlar chiqariladi.
    q = str(query or '').strip()
    if len(q) < 2: raise ValueError('Tovar nomidan kamida 2 belgi yozing')
    found = {}
    for variant in dict.fromkeys([q, q.replace('x', 'х').replace('X', 'Х'), q.replace('х', 'x').replace('Х', 'X')]):
        for r in await reader.onec.t.query(E_NOMENCLATURE, [Cond('Description', 'substringof', variant)], top=50):
            if not r.get('IsFolder') and r.get('Ref_Key'): found[r['Ref_Key']] = r
    exact = [r for r in found.values() if _norm(r.get('Description')) == _norm(q)]
    return exact or sorted(found.values(), key=lambda r: str(r.get('Description')))


async def item_movements(session, query, start='', end=''):
    """Tovar kartochkasi: davr boshi/oxiri qoldig'i va har bir kirim/chiqim (hujjat, kontragent, miqdor, summa)."""
    a, b = period(start, end)
    async with LOCKS.setdefault(session.firm_id, asyncio.Lock()):
        reader = Reader(onec_for(session.firm_id), db.firm_settings(session.firm_id)['inn'], shared_refs(session.firm_id))
        await reader.ready()
        if reader.onec.mode != 'live': raise ValueError('Tovar kartochkasi faqat jonli 1C ulanishida ishlaydi')
        items = await find_items(reader, query)
        if not items: return {'topildi': 0, 'variantlar': []}
        if len(items) > 1:
            return {'topildi': len(items), 'izoh': 'Bir nechta tovar topildi — aniq nomini yozing.',
                    'variantlar': [{'tovar': r.get('Description'), 'mxik': r.get('КодИКПУ') or r.get('КодИзКлассификатора') or ''}
                                   for r in items[:30]]}
        item = items[0]
        key = item['Ref_Key']
        uuid.UUID(key)
        org = Cond('Организация_Key', 'eq', Guid(reader.org['Ref_Key']))
        cast = Cast(key, E_NOMENCLATURE)
        span = quote(f"{E_REGISTER}/RecordsWithExtDimensions(StartPeriod=datetime'{datetime.combine(a, time.min):%Y-%m-%dT%H:%M:%S}',"
                     f"EndPeriod=datetime'{datetime.combine(b, time(23, 59, 59)):%Y-%m-%dT%H:%M:%S}')", safe="(),='/")
        moves, seen = [], set()
        for col, sign in (('Dr', 1), ('Cr', -1)):
            for i in (1, 2, 3):
                for r in await _item_rows(reader, span, [org, Cond(f'ExtDimension{col}{i}', 'eq', cast)]):
                    if r.get('Active') is False: continue
                    code = await reader.code(r.get(f'Account{col}_Key'))
                    if not code.startswith(STOCK_PREFIXES): continue
                    sig = (r.get('Recorder'), r.get('LineNumber'), col)
                    if sig in seen: continue
                    seen.add(sig)
                    moves.append((r, col, sign, code))
        end_path = quote(f"{E_REGISTER}/Balance(Period=datetime'{datetime.combine(b, time(23, 59, 59)):%Y-%m-%dT%H:%M:%S}')", safe="(),='/")
        close_qty, close_sum = 0., 0.
        for i in (1, 2, 3):
            for r in await _item_rows(reader, end_path, [org, Cond(f'ExtDimension{i}', 'eq', cast)]):
                if (await reader.code(r.get('Account_Key'))).startswith(STOCK_PREFIXES):
                    close_qty += amount(r.get('КоличествоBalance') or 0); close_sum += amount(r.get('СуммаBalance') or 0)
        rows, by_doc = [], {}
        for r, col, sign, code in moves:
            entity = str(r.get('Recorder_Type') or '').split('.')[-1]
            doc = await reader.ref(entity, r.get('Recorder')) if entity.startswith('Document_') else {}
            if doc: reader.check_org([doc])
            cp = await reader.ref(E_COUNTERPARTY, OneCService.counterparty_of(doc)) if doc else {}
            lines = [l for l in (doc.get('Товары') or []) if l.get('Номенклатура_Key') == key]
            qty = amount(r.get('Количество' + col) or 0)
            # Bir hujjatdagi bir necha qator (partiya/ombor) bitta qatorga: hujjat summasi ikki marta sanalmasin.
            row = by_doc.get((r.get('Recorder'), col))
            if row is None:
                row = by_doc[(r.get('Recorder'), col)] = {
                    'sana': str(r.get('Period'))[:10], 'hujjat': DOC_KIND.get(entity, entity.replace('Document_', '')),
                    'raqam': doc.get('Number') or '', 'kontragent': cp.get('Description') or '', 'stir': cp.get('ИНН') or '',
                    'kirim': 0., 'chiqim': 0., 'schyot': code, 'hisob_summa': 0.,
                    'hujjatdagi_summa': round(sum(amount(l.get('Сумма') or 0) for l in lines), 2) if lines else None}
                rows.append(row)
            row['kirim' if sign > 0 else 'chiqim'] += qty
            row['hisob_summa'] = round(row['hisob_summa'] + amount(r.get('Сумма') or 0), 2)
        rows.sort(key=lambda x: (x['sana'], x['raqam']))
        total_in = round(sum(x['kirim'] for x in rows), 3)
        total_out = round(sum(x['chiqim'] for x in rows), 3)
        unit = await reader.ref('Catalog_КлассификаторЕдиницИзмерения', item.get('ЕдиницаИзмерения_Key'))
        return {'tovar': item.get('Description'), 'mxik': item.get('КодИКПУ') or item.get('КодИзКлассификатора') or '', 'birlik': unit.get('Description') or '',
                'davr': {'from': a.isoformat(), 'to': b.isoformat()},
                'boshlangich_qoldiq': round(close_qty - total_in + total_out, 3), 'kirim_jami': total_in,
                'chiqim_jami': total_out, 'oxirgi_qoldiq': round(close_qty, 3), 'oxirgi_qoldiq_summa': round(close_sum, 2),
                'harakatlar': rows}


async def income_only(session, start='', end=''):
    # Faqat davr foyda-zarari (aylanma, ~1 s): qoldiq va qarzlarni qayta o'qimasdan.
    a,b = period(start,end)
    async with LOCKS.setdefault(session.firm_id, asyncio.Lock()):
        reader = Reader(onec_for(session.firm_id), db.firm_settings(session.firm_id)['inn'], shared_refs(session.firm_id))
        await reader.ready()
        return {'period': {'from': a.isoformat(), 'to': b.isoformat()}, 'income': income(await reader.ledger(a,b))}


async def documents(session, kind, start='', end='', page=1, search=''):
    if kind not in DOC_TYPES: raise ValueError('Hujjat turi noto‘g‘ri')
    a,b = period(start,end)
    async with LOCKS.setdefault(session.firm_id, asyncio.Lock()):
        reader = Reader(onec_for(session.firm_id), db.firm_settings(session.firm_id)['inn'], shared_refs(session.firm_id))
        await reader.ready()
        rows = await reader.rows(DOC_TYPES[kind], [Cond('Date','ge',DT(datetime.combine(a,time.min))),
                 Cond('Date','le',DT(datetime.combine(b,time(23,59,59))))])
        for r in rows:
            try:d=date.fromisoformat(str(r.get('Date'))[:10])
            except ValueError:raise ValueError('Hujjat sanasi olinmagan') from None
            if not a<=d<=b or not r.get('Ref_Key'):raise ValueError('Hujjat davri yoki identifikatori mos emas')
        result = [await reader.brief(kind,r) for r in rows]
        q = search.casefold()
        result = [r for r in result if not q or any(q in str(r[k]).casefold() for k in ('number','counterparty','inn','source_number'))]
        result.sort(key=lambda r:(r['date'],r['number']),reverse=True)
        return {'rows':result[(page-1)*50:page*50], 'count':len(result), 'page':page}


async def document(session, kind, key):
    async with LOCKS.setdefault(session.firm_id, asyncio.Lock()):
        r = Reader(onec_for(session.firm_id), db.firm_settings(session.firm_id)['inn'], shared_refs(session.firm_id))
        await r.ready()
        return await r.document(kind,key)


# ---------------------------------------------------------------- bitta schyot qoldig'i (Telegram hisobotlari)
# schyot: (nomi, odatdagi tomon: +1 debet / −1 kredit, teskari qoldiq nima degani)
ACCOUNT_REPORTS = {
    '4010': ('Mijozlarning bizga qarzi', 1, 'Mijozlar ortiqcha to‘lagan'),
    '6010': ('Bizning yetkazib beruvchilarga qarzimiz', -1, 'Biz ortiqcha to‘laganmiz'),
    '4310': ('Biz bergan avanslar', 1, 'Teskari qoldiq (1C da tekshiring)'),
    '6310': ('Mijozlardan olingan avanslar', -1, 'Teskari qoldiq (1C da tekshiring)'),
}


async def _account_rows(reader, code, at):
    if reader.onec.mode == 'demo':
        return [r for r in await reader.balances(at) if r['_code'].startswith(code)]
    cache_key = ('accounts', code)
    keys = reader.shared.get(cache_key)
    if keys is None:
        chart = await reader.onec.t.query(E_ACCOUNTS, [], top=LIMIT)
        keys = reader.shared[cache_key] = [a['Ref_Key'] for a in chart if re.sub(r'\D', '', str(a.get('Code') or '')).startswith(code)]
    if not keys: raise ValueError(f'1C hisoblar rejasida {code} schyoti topilmadi')
    path = quote(f"{E_REGISTER}/Balance(Period=datetime'{at:%Y-%m-%dT%H:%M:%S}')", safe="(),='/")
    result = []
    for key in keys:
        rows = await _item_rows(reader, path, [Cond('Организация_Key', 'eq', Guid(reader.org['Ref_Key'])), Cond('Account_Key', 'eq', Guid(key))])
        if any(r.get('Account_Key') != key for r in rows): raise ValueError('1C schyot filtri tasdiqlanmadi')
        result.extend(rows)
    return result


async def account_report(session, code, names=True):
    """Schyotning hozirgi qoldig'i kontragentlar bo'yicha: bitta-ikkita tez GET, butun balans o'qilmaydi.

    Odatdagi va teskari qoldiq bir-biridan ayrilmaydi — alohida ko'rsatiladi. Kontragenti yo'q qator ham jamiga kiradi."""
    title, sign, reversed_title = ACCOUNT_REPORTS[code]
    at = datetime.combine(datetime.now(TZ).date(), time(23, 59, 59))
    async with LOCKS.setdefault(session.firm_id, asyncio.Lock()):
        reader = Reader(onec_for(session.firm_id), db.firm_settings(session.firm_id)['inn'], shared_refs(session.firm_id))
        await reader.ready()
        groups = {False: {}, True: {}}
        for r in await _account_rows(reader, code, at):
            value = amount(r.get('СуммаBalance')) * sign
            if abs(value) <= .005: continue
            cp = next((r.get(f'ExtDimension{i}') for i in (1, 2, 3)
                       if str(r.get(f'ExtDimension{i}_Type') or '').split('.')[-1] == E_COUNTERPARTY), None)
            side = groups[value < 0]
            side[cp] = side.get(cp, 0.) + abs(value)
        out = {'code': code, 'title': title, 'reversed_title': reversed_title, 'as_of': at.date().isoformat()}
        for name, side in (('rows', groups[False]), ('reversed', groups[True])):
            rows = []
            for cp, value in sorted(side.items(), key=lambda x: -x[1]):
                rec = await reader.ref(E_COUNTERPARTY, cp) if names and cp else {}
                rows.append({'name': rec.get('Description') or ('Nomi olinmagan' if cp else 'Kontragent ko‘rsatilmagan'),
                             'inn': rec.get('ИНН') or rec.get('ПИНФЛ') or '', 'amount': round(value, 2)})
            out[name] = rows
        out['total'] = round(sum(r['amount'] for r in out['rows']), 2)
        out['reversed_total'] = round(sum(r['amount'] for r in out['reversed']), 2)
        return out


def account_xlsx(data, firm_name):
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = data['code']
    bold = Font(bold=True)
    day = '.'.join(reversed(data['as_of'].split('-')))
    n = 0

    def put(values, font=None):
        nonlocal n
        n += 1
        for col, v in enumerate(values, 1):
            c = ws.cell(n, col, v)
            if isinstance(v, str): c.data_type = 's'  # «=…» bilan boshlangan nom formula bo'lib qolmasin
            else: c.number_format = '#,##0.00' if isinstance(v, float) else '0'
            if font: c.font = font
    put([f"{data['code']} — {data['title']}"], bold)
    put([f"{firm_name}, {day} holatiga"])
    for title, rows, total in ((data['title'], data['rows'], data['total']), (data['reversed_title'], data['reversed'], data['reversed_total'])):
        if rows is data['reversed'] and not rows: continue
        put([])
        if rows is data['reversed']: put([title], bold)
        put(['№', 'Kontragent', 'STIR', 'Summa (so‘m)'], bold)
        for i, r in enumerate(rows, 1): put([i, r['name'], r['inn'], float(r['amount'])])
        put(['', 'Jami', '', float(total)], bold)
    for col, width in zip('ABCD', (6, 48, 18, 22)): ws.column_dimensions[col].width = width
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
