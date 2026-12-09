"""E-DOCS fakturasi → 1C da QORALAMA (o'tkazilmagan) kirim yoki chiqim hujjati.

Egasi qarori (2026-12-08, "Kirim va chiqim"): faqat ПоступлениеТоваровУслуг va РеализацияТоваровУслуг, faqat
Posted=false. Kontragent, shartnoma, nomenklatura YARATILMAYDI — 1C da bo'lmasa qoralama to'xtaydi. O'tkazish
(Post), o'zgartirish va o'chirish yo'q. Har bir qoralama buxgalter tasdig'i bilan, bitta POST, qayta yuborilmaydi.
Barcha o'qishlar — GET; yozish faqat services_1c.draft_scope() ichida.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
import hashlib
import math
import re

from services_1c import (Cond, DT, Guid, E_CONTRACT, E_COUNTERPARTY, E_NOMENCLATURE, E_PURCHASE, E_SALES, FIELDS,
                         ODataError, OneCService, _is_empty_key, draft_scope)
import services_ehf
from services_notion import LOOKALIKE, name_key

ENTITY = {'in': E_PURCHASE, 'out': E_SALES}
CONTRACT_KIND = {'in': 'СПоставщиком', 'out': 'СПокупателем'}
# Namuna hujjatdan ko'chiriladigan sarlavha rekvizitlari (konfiguratsiyada yo'qlari filter_payload da tushadi)
HEADER_COPY = ('ВалютаДокумента_Key', 'ВидОперации', 'КратностьВзаиморасчетов', 'КурсВзаиморасчетов',
               'СпособЗачетаАвансов', 'Склад_Key', 'Подразделение_Key', 'Ответственный_Key',
               'СчетУчетаРасчетовСКонтрагентом_Key', 'СчетУчетаРасчетовПоАвансам_Key', 'СчетУчетаРасчетовПоТаре_Key',
               'БанковскийСчетОрганизации_Key', 'ГлавныйБухгалтер_Key', 'Руководитель_Key', 'ВидЭлектронногоДокумента',
               'ТипЦен_Key', 'УчитыватьНДС')
VAT_CODES = {12.0: 'НДС12', 15.0: 'НДС15', 20.0: 'НДС20'}
MAX_LINES = 300
TEMPLATES = 5
NAME_FIELDS = ('Description', 'НаименованиеПолное', 'НаименованиеЭДО')


class DraftError(Exception):
    def __init__(self, message: str, status: int = 400, rejected: bool = True):
        super().__init__(message)
        self.status = status
        self.rejected = rejected  # True — 1C ga hech narsa yetmagan yoki 1C aniq rad etgan


def draftable(row: dict) -> str:
    """Bo'sh satr — qoralama tayyorlash mumkin; aks holda sababi."""
    if row.get('kind') != 'ehf' or row.get('flow') not in ENTITY:
        return 'Faqat E-DOCS kirim/chiqim fakturasidan qoralama tayyorlanadi.'
    if row.get('reconcile') != 'missing':
        return 'Qoralama faqat «1C da topilmadi» holatidagi faktura uchun (sverka to‘liq bo‘lishi kerak).'
    if row.get('ehf_status') not in services_ehf.ACTIVE:
        return 'Faqat imzolangan / yuborilgan faktura uchun.'
    if row.get('parse_error') or not row.get('items'):
        return 'Faktura tovar qatorlari o‘qilmagan — qoralama tayyorlanmaydi.'
    if len(row['items']) > MAX_LINES:
        return f'Faktura juda katta ({len(row["items"])} qator) — qo‘lda kiriting.'
    return ''


def _num(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _vat_code(rate, template_codes: list[str]) -> str:
    for code in template_codes:  # firmaning o'z yozuvi (НДС12 / БезНДС / НДС0) birinchi
        if services_ehf.vat_rate(code) == rate:
            return code
    if rate is None or rate == 0:
        return 'БезНДС'
    return VAT_CODES.get(float(rate), f'НДС{int(rate)}')


def _line_accounts(line: dict) -> dict:
    """Namuna qatoridan: schyotlar, subkontolar va QQS hisobi usuli."""
    return {k: v for k, v in line.items() if k.startswith(('Счет', 'Субконто', 'СпособУчетаНДС'))
            and not (k.endswith('_Key') and _is_empty_key(v))}


async def _org(onec: OneCService, inn: str) -> dict:
    org = await onec.organization()
    if not inn or not org or str(org.get('ИНН') or org.get('ПИНФЛ') or '') != str(inn):
        raise DraftError('1C tashkiloti STIRi firma STIRi bilan tasdiqlanmadi — to‘xtatildi.', 409)
    return org


async def _templates(onec: OneCService, entity: str, org_key: str, cp_cond: Cond | None) -> list[dict]:
    """Shu turdagi oxirgi o'tkazilgan «Товары» hujjatlari: avval shu kontragentniki, bo'lmasa umumiy."""
    base = [Cond('Организация_Key', 'eq', Guid(org_key)), Cond('Posted', 'eq', True), Cond('DeletionMark', 'eq', False)]
    for conds in ([*base, cp_cond] if cp_cond else None, base):
        if conds is None:
            continue
        rows = await onec.t.query(entity, conds, top=TEMPLATES, orderby='Date desc')
        rows = [r for r in rows if r.get('Организация_Key') == org_key and r.get('Товары')]
        goods = [r for r in rows if r.get('ВидОперации') in (None, '', 'Товары')]
        if goods:
            return goods
    return []


async def _contract(onec: OneCService, flow: str, cp_key: str, org_key: str, templates: list[dict]) -> dict:
    own = [t.get('ДоговорКонтрагента_Key') for t in templates if onec.counterparty_of(t) == cp_key]
    if own and not _is_empty_key(own[0]):
        c = await onec.t.get(E_CONTRACT, own[0]) or {}
        if c and not c.get('DeletionMark'):
            return c
    rows = await onec.t.query(E_CONTRACT, [Cond('Owner_Key', 'eq', Guid(cp_key)), Cond('DeletionMark', 'eq', False)], top=20)
    rows = [r for r in rows if r.get('ВидДоговора') == CONTRACT_KIND[flow]
            and (_is_empty_key(r.get('Организация_Key')) or r.get('Организация_Key') == org_key)]
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise DraftError('Kontragentda mos shartnoma yo‘q (' + CONTRACT_KIND[flow] + '). Dastur shartnoma '
                         'yaratmaydi — 1C da qo‘shing yoki qo‘lda kiriting.')
    raise DraftError(f'Kontragentda {len(rows)} ta mos shartnoma bor, qaysi biri noaniq — qo‘lda kiriting.')


async def _duplicates(onec: OneCService, row: dict, entity: str, org_key: str, cp: dict, cp_cond: Cond | None) -> list[dict]:
    """Yuborishdan oldin qayta GET: shu kontragentning ±45 kunlik hujjatlari (o'chirilganlari ham) va
    (kirimda) shu kiruvchi raqamli hujjatlar. services_ehf.matching mos deb topsa — qoralama yaratilmaydi."""
    d = date.fromisoformat(row['date'][:10])
    conds = [Cond('Организация_Key', 'eq', Guid(org_key)),
             Cond('Date', 'ge', DT(datetime.combine(d - timedelta(days=45), datetime.min.time()))),
             Cond('Date', 'le', DT(datetime.combine(d + timedelta(days=45), datetime.max.time()).replace(microsecond=0)))]
    found = await onec.t.query(entity, conds + ([cp_cond] if cp_cond else []), top=500)
    if entity == E_PURCHASE and row.get('number'):
        found += await onec.t.query(entity, [Cond('Организация_Key', 'eq', Guid(org_key)),
                                             Cond('НомерВходящегоДокумента', 'eq', str(row['number']))], top=50)
    names = {cp['Ref_Key']: cp}
    cands, seen = [], set()
    for rec in found:
        if rec.get('Организация_Key') != org_key or rec.get('Ref_Key') in seen:
            continue
        seen.add(rec.get('Ref_Key'))
        key = onec.counterparty_of(rec)
        if key and key not in names:
            names[key] = await onec.t.get(E_COUNTERPARTY, key) or {}
        cands.append(services_ehf.candidate(dict(rec, _entity=entity), names))
    matches, _ = services_ehf.matching(row, cands)
    if matches:
        return matches
    # Yumshoq tekshiruv: 1C da sana boshqacha kiritilgan bo'lishi mumkin (masalan sotuv 30.11, EHF 02.12).
    # Shu kontragentda raqam oxiri («0000-000000000592» ↔ «592») yoki summa mos kelsa — dublikat deb to'xtatiladi.
    tail = _tail(row.get('number'))
    return [c for c in cands if c['inn'] and c['inn'] == str(row.get('counterparty_inn') or '')
            and ((tail and tail in {_tail(c.get('number')), _tail(c.get('in_number'))})
                 or (c['amount'] is not None and abs(c['amount'] - float(row.get('amount') or 0)) <= .01))]


def _tail(value) -> str:
    return re.sub(r'\D', '', str(value or '')).lstrip('0')


def _digits(text) -> list[str]:
    """Kesim/o'lcham raqamlari: «3х2,5» → ['3', '2.5'] (kuchlanish va izohlar name_key da olib tashlangan)."""
    return [d.replace(',', '.') for d in re.findall(r'\d+(?:[.,]\d+)?', name_key(text))]


def _plain(text) -> str:
    return re.sub(r'\s+', ' ', str(text or '').lower().translate(LOOKALIKE)).strip()


def _rank(name, rec: dict) -> tuple:
    """Variantlar tartibi: raqamlari to'liq mos kelgani birinchi, keyin matn o'xshashligi (rang ham hisobga olinadi)."""
    texts = [rec.get(f) for f in NAME_FIELDS if rec.get(f)] or ['']
    letters = lambda t: re.sub(r'[^a-zа-я]', '', _plain(re.sub(r'\d+(?:[.,]\d+)?', ' ', str(t or ''))))
    return (-max(_digits(t) == _digits(name) for t in texts),
            -max(SequenceMatcher(None, letters(name), letters(t)).ratio() for t in texts),  # marka: ППГнг ≠ ВВГнг
            -max(SequenceMatcher(None, _plain(name), _plain(t)).ratio() for t in texts))


async def _by_code(onec: OneCService, ikpu: str, cache: dict) -> dict[str, dict]:
    """MXIK bo'yicha nomenklaturalar (faqat kerakli maydonlar; bitta prepare ichida bir marta)."""
    if ikpu in cache:
        return cache[ikpu]
    props = await onec.entity_props(E_NOMENCLATURE)
    fields = [FIELDS['ikpu']] if props is None else [f for f in (FIELDS['ikpu'], FIELDS['ikpu_alt']) if f in props['header']]
    select = None if props is None else [f for f in ('Ref_Key', 'IsFolder', 'Услуга', 'ЕдиницаИзмерения_Key', *NAME_FIELDS, *fields)
                                         if f == 'Ref_Key' or f in props['header']]
    out: dict[str, dict] = {}
    for field in fields if ikpu else []:
        for r in await onec.t.query(E_NOMENCLATURE, [Cond(field, 'eq', ikpu), Cond('DeletionMark', 'eq', False)],
                                    top=300, select=select):
            if not r.get('IsFolder'):
                out[r['Ref_Key']] = r
    cache[ikpu] = out
    return out


async def _nomenclature(onec: OneCService, item: dict, history: dict[str, list[str]],
                        cache: dict | None = None) -> tuple[dict | None, list[dict], str]:
    """Faktura qatori → 1C nomenklaturasi. Natija: (tanlangan, variantlar, izoh). Yaratilmaydi."""
    ikpu = str(item.get('ikpu') or '').strip()
    by_code = await _by_code(onec, ikpu, {} if cache is None else cache)
    want = name_key(item.get('name'))
    by_descr = [r for r in by_code.values() if want and name_key(r.get('Description')) == want]
    named = [r for r in by_code.values() if want and want in {name_key(r.get(f)) for f in NAME_FIELDS if r.get(f)}]
    for group in (by_descr, named):
        if len(group) == 1:
            return group[0], [], 'MXIK va nomi bo‘yicha'
    if item.get('name'):
        exact = await onec.t.query(E_NOMENCLATURE, [Cond('Description', 'eq', str(item['name'])),
                                                    Cond('DeletionMark', 'eq', False)], top=5)
        exact = [r for r in exact if not r.get('IsFolder')]
        if len(exact) == 1:
            return exact[0], [], 'nomi bo‘yicha'
    used = {k for k in history.get(ikpu, []) if k in by_code}
    for group in (used, used & {r['Ref_Key'] for r in named}):
        if len(group) == 1:
            return by_code[next(iter(group))], [], 'shu kontragentning oldingi hujjatidan (MXIK)'
    options = sorted(named or by_code.values(), key=lambda r: _rank(item.get('name'), r))
    if len(options) == 1:
        return options[0], [], 'MXIK bo‘yicha yagona — nomini tekshiring'
    return None, [{'key': r['Ref_Key'], 'name': r.get('Description') or ''} for r in options[:40]], \
        (('MXIK bo‘yicha bir nechta — tanlang' if _rank(item.get('name'), options[0])[0] == -1 else
          '⚠️ aynan shu o‘lcham 1C da topilmadi — tanlashdan oldin tekshiring')
         if options else '1C da topilmadi (MXIK/nom) — dastur yaratmaydi')


async def prepare(row: dict, settings: dict, onec: OneCService) -> dict:
    """Faqat GET: qoralama tanasini tayyorlaydi va ko'rsatish uchun qaytaradi (1C ga hech narsa yuborilmaydi)."""
    reason = draftable(row)
    if reason:
        raise DraftError(reason)
    if onec.mode not in ('live', 'demo'):
        raise DraftError('1C ga jonli ulanish yo‘q — qoralama tayyorlanmaydi.')
    flow, entity = row['flow'], ENTITY[row['flow']]
    try:
        meta = await onec._metadata()
        if entity not in meta['sets'] and onec.mode == 'live':
            raise DraftError(f'«{entity}» OData da nashr qilinmagan.')
        org = await _org(onec, str(settings.get('inn') or ''))
        cp = await onec.find_counterparty(str(row.get('counterparty_inn') or ''))
        if not cp:
            raise DraftError('Kontragent (STIR ' + str(row.get('counterparty_inn') or '—') + ') 1C da yo‘q. '
                             'Dastur kontragent yaratmaydi — avval 1C da qo‘shing.')
        cp_cond = await onec.counterparty_cond(entity, cp['Ref_Key'])
        dups = await _duplicates(onec, row, entity, org['Ref_Key'], cp, cp_cond)
        if dups:
            d = dups[0]
            raise DraftError(f'1C da o‘xshash hujjat bor: № {d.get("number") or "—"} ({d.get("date")})'
                             + (' — o‘chirishga belgilangan' if d.get('deleted') else '') + '. Qoralama yaratilmadi.', 409)
        templates = await _templates(onec, entity, org['Ref_Key'], cp_cond)
        if not templates:
            raise DraftError('Namuna yo‘q: 1C da shu turdagi o‘tkazilgan «Товары» hujjati topilmadi.')
        contract = await _contract(onec, flow, cp['Ref_Key'], org['Ref_Key'], templates)
        own_tpl = [t for t in templates if onec.counterparty_of(t) == cp['Ref_Key']]
        tpl = (own_tpl or templates)[0]
        tpl_lines = [ln for t in (own_tpl or templates) for ln in t.get('Товары') or []]
        by_nom = {}
        for ln in tpl_lines:
            by_nom.setdefault(ln.get('Номенклатура_Key'), ln)
        history: dict[str, list[str]] = {}
        nom_cache: dict[str, dict] = {}
        for ln in (ln for t in own_tpl for ln in t.get('Товары') or []):
            key = ln.get('Номенклатура_Key')
            if key and key not in nom_cache:
                nom_cache[key] = await onec.t.get(E_NOMENCLATURE, key) or {}
            code = str(nom_cache.get(key, {}).get(FIELDS['ikpu_alt']) or nom_cache.get(key, {}).get(FIELDS['ikpu']) or '')
            if code:
                history.setdefault(code, []).append(key)
        vat_codes = list(dict.fromkeys(str(ln.get('СтавкаНДС')) for ln in tpl_lines if ln.get('СтавкаНДС')))
        lines, problems, code_cache = [], [], {}
        for i, item in enumerate(row['items']):
            qty, total, vat = _num(item.get('qty')), _num(item.get('total')), _num(item.get('vat_sum'))
            nom, options, note = await _nomenclature(onec, item, history, code_cache)
            if not qty or qty <= 0 or total is None:
                problems.append(f'{i + 1}-qator: miqdor yoki summa noto‘g‘ri.')
            if not nom and not options:
                problems.append(f'{i + 1}-qator «{item.get("name", "")}»: {note}.')
            if nom and nom.get('Услуга'):
                problems.append(f'{i + 1}-qator «{nom.get("Description")}» — xizmat; hozircha faqat tovar qatorlari.')
            lines.append({'i': i, 'name': item.get('name') or '', 'ikpu': item.get('ikpu') or '', 'qty': qty,
                          'total': total, 'vat_sum': vat, 'vat_rate': item.get('vat_rate'),
                          'vat_code': _vat_code(item.get('vat_rate'), vat_codes),
                          'nom_key': nom['Ref_Key'] if nom else '', 'nom_name': (nom or {}).get('Description', ''),
                          'unit_key': (nom or {}).get('ЕдиницаИзмерения_Key') or '', 'note': note, 'options': options})
    except ODataError as e:
        raise DraftError(f'1C dan o‘qib bo‘lmadi: {e}', 502) from None
    total = sum(ln['total'] or 0 for ln in lines)
    if abs(total - float(row.get('amount') or 0)) > 0.05:
        problems.append('Qatorlar yig‘indisi faktura summasiga teng emas.')
    header = {k: tpl[k] for k in HEADER_COPY if k in tpl and not (k.endswith('_Key') and _is_empty_key(tpl[k]))}
    header.update({'Date': f'{row["date"][:10]}T12:00:00', 'Организация_Key': org['Ref_Key'],
                   **(await onec.counterparty_payload(entity, cp['Ref_Key'])),
                   'ДоговорКонтрагента_Key': contract['Ref_Key'], 'СуммаВключаетНДС': True,
                   'СуммаДокумента': round(total, 2),
                   'Комментарий': f'BUXGALTER AI: E-DOCS faktura № {row["number"]} ({row["date"][:10]}) qoralamasi'})
    if flow == 'in':
        header.update({'НомерВходящегоДокумента': str(row['number']), 'ДатаВходящегоДокумента': f'{row["date"][:10]}T00:00:00'})
    header['ВидОперации'] = header.get('ВидОперации') or 'Товары'
    preview = {'flow': flow, 'entity': entity, 'direction': 'kirim' if flow == 'in' else 'chiqim',
               'number': row['number'], 'date': row['date'][:10], 'amount': row.get('amount'),
               'counterparty': cp.get('Description') or row.get('counterparty_name') or '',
               'counterparty_inn': row.get('counterparty_inn') or '', 'contract': contract.get('Description') or '',
               'template': tpl.get('Number') or ''}
    revision = hashlib.sha256(repr((header, lines, problems)).encode()).hexdigest()[:16]
    return {'preview': preview, 'lines': lines, 'problems': problems, 'ready': not problems,
            'header': header, 'tpl_lines': {k: _line_accounts(v) for k, v in by_nom.items() if k},
            'tpl_default': _line_accounts(tpl_lines[0]) if tpl_lines else {}, 'source_id': row['source_id'],
            'revision': revision}


def build_body(prepared: dict, choices: dict[str, str] | None = None) -> dict:
    """Tasdiqlangan ko'rinish + tanlangan nomenklaturalar → POST tanasi (Posted=false)."""
    if not prepared.get('ready'):
        raise DraftError('Qoralamada to‘sqinliklar bor — yuborilmadi.')
    choices = choices or {}
    goods = []
    for ln in prepared['lines']:
        key = ln['nom_key']
        if not key:
            pick = choices.get(str(ln['i']))
            if not pick or pick not in {o['key'] for o in ln['options']}:
                raise DraftError(f'{ln["i"] + 1}-qator uchun nomenklatura tanlanmagan.')
            key = pick
        qty, total = ln['qty'], ln['total']
        line = {**(prepared['tpl_lines'].get(key) or prepared['tpl_default']),
                'Номенклатура_Key': key, 'Количество': qty, 'Цена': round(total / qty, 2), 'Сумма': round(total, 2),
                'СтавкаНДС': ln['vat_code'], 'СуммаНДС': round(ln['vat_sum'] or 0, 2), 'Коэффициент': 1}
        if ln.get('unit_key') and not _is_empty_key(ln['unit_key']):
            line['ЕдиницаИзмерения_Key'] = ln['unit_key']
        goods.append(line)
    return {**prepared['header'], 'Товары': goods, 'Posted': False, 'DeletionMark': False}


async def create(prepared: dict, row: dict, settings: dict, onec: OneCService, choices: dict | None = None) -> dict:
    """Bitta POST (Posted=false). Oldin dublikat qayta tekshiriladi. Qayta urinish yo'q."""
    body = build_body(prepared, choices)
    entity = prepared['preview']['entity']
    try:
        org = await _org(onec, str(settings.get('inn') or ''))
        cp = await onec.find_counterparty(str(row.get('counterparty_inn') or ''))
        if not cp:
            raise DraftError('Kontragent 1C da topilmadi.')
        if await _duplicates(onec, row, entity, org['Ref_Key'], cp, await onec.counterparty_cond(entity, cp['Ref_Key'])):
            raise DraftError('Shu orada 1C da o‘xshash hujjat paydo bo‘ldi — qoralama yaratilmadi.', 409)
    except ODataError as e:
        raise DraftError(f'1C dan o‘qib bo‘lmadi: {e}', 502) from None
    try:
        with draft_scope(entity):
            res = await onec.create_draft(entity, body)
    except ODataError as e:
        text = str(e)
        # 4xx (huquq yo'q, rekvizit xatosi, nginx 403) — 1C hujjat yaratmagan; ulanish uzilishi / 5xx — noma'lum
        rejected = any(s in text for s in ('403', 'ruxsat bermadi', '400', '🔒', 'OData xatosi 4'))
        raise DraftError(text, 502, rejected=rejected) from None
    if res.get('posted'):
        raise DraftError('1C hujjatni o‘tkazilgan deb qaytardi — kutilmagan holat, 1C da darhol tekshiring.', 502, rejected=False)
    return res
