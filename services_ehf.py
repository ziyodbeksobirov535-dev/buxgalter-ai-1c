"""E-DOCS ↔ 1C: faqat o'qish, alohida kirim/chiqim va ikki tomonlama sverka."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
import hashlib
import math
import re

from services_1c import Cond, DT, Guid, E_COUNTERPARTY, E_NOMENCLATURE, OneCService, ODataError
from services_notion import LOOKALIKE

ENTITIES = {
    'in': ('Document_ПоступлениеТоваровУслуг', 'Document_СчетФактураПолученный'),
    'out': ('Document_РеализацияТоваровУслуг', 'Document_СчетФактураВыданный'),
}
ACTIVE = {'signed', 'sended', 'received'}
DELETED = {'deleted', 'erased'}


def number(value):
    value = re.sub(r'^(?:№\s*|N[OО]?\.?\s*(?=\d))', '', str(value or '').strip(), flags=re.I).casefold()
    value = re.sub(r'\s+', '', value).translate(LOOKALIKE)  # «859/k» va «859/к» bir xil
    return re.sub(r'\d+', lambda m: str(int(m[0])), value)


def day(value):
    try:
        d = date.fromisoformat(str(value)[:10])
        return d if d.year > 1 else None
    except ValueError:
        return None


def vat_rate(value):
    """1C dagi «НДС12» / «БезНДС» / «НДС0» → 12 / 0 / 0; noma'lum bo'lsa None."""
    text = str(value or '')
    if not text:
        return None
    if 'Без' in text or 'НеОблага' in text:
        return 0.0
    digits = re.search(r'\d+', text)
    return float(digits[0]) if digits else None


def base_row(inv):
    flow = inv.get('flow', 'in')
    row = {'id': 'e-' + hashlib.sha1(f"{flow}|{inv['id']}".encode()).hexdigest()[:12],
           'kind': 'ehf', 'flow': flow, 'source_id': inv['id'], 'roaming_id': inv.get('roaming_id', ''), 'entity': ENTITIES[flow][0],
           'direction': 'kirim' if flow == 'in' else 'chiqim', 'date': inv['date'], 'number': inv['number'],
           'amount': inv['total'], 'counterparty_name': inv.get('counterparty_name', inv.get('seller_name', '')),
           'counterparty_inn': inv.get('counterparty_inn', inv.get('seller_inn', '')),
           'ehf_status': inv.get('ehf_status', 'signed'), 'ehf_status_label': inv.get('ehf_status_label', 'Tasdiqlangan'),
           'items': inv.get('items', []), 'parse_error': inv.get('parse_error'),
           'purpose': 'EHF: ' + ', '.join(i['name'] for i in inv.get('items', []))[:300],
           'account': '60.10' if flow == 'in' else '40.10', 'account_source': 'rules',
           'account_badge': 'EHF sverka — faqat o‘qish', 'advance_account': '', 'settlement_note': '',
           'posting_note': '', 'operation': '', 'learned': None, 'blockers': [], 'diffs': [], 'comparison_warnings': [], 'notes': [], 'match': None,
           'counterparty_key': None, 'mfo': '', 'account_no': '', 'posted': False, 'posted_ref': None,
           'posted_number': None, 'error': None, 'read_only': True, 'selectable': False, 'overridable': False}
    return row


def result(row, code, status, text, matches=(), diffs=()):
    row.update(reconcile=code, status=status, status_label=text, status_reason=text,
               diffs=list(diffs), match=matches[0] if matches else None,
               matches=list(matches), dup_kind='exact' if code == 'matched' else 'none')
    return row


def issue_of(row):
    """Qatorning asosiy muammosi — «Bugun» ro'yxati uchun bitta kod; muammo bo'lmasa None."""
    code, flow = row.get('reconcile'), row.get('flow', 'in')
    if code is None:  # eski Didox oqimi
        if row.get('posted'): return None
        return {'new': 'missing_' + flow, 'unchecked': 'unchecked', 'discrepancy': 'amount'}.get(row.get('status'))
    if code == 'missing':
        # Kirim hali imzolanmagan — avval EHF da qaror qilinadi, keyin 1C ga kiritiladi
        return 'pending_in' if flow == 'in' and row['ehf_status'] in ('sended', 'received') else 'missing_' + flow
    if code == 'onec_only': return 'onec_only_' + flow
    if code in ('deleted_in_1c', 'correction', 'unchecked'): return code
    if code == 'differences':
        d = row.get('diffs') or []
        def has(*starts): return any(x.startswith(starts) for x in d)
        if has('Kontragent'): return 'counterparty'
        if has('Bir turdagi', 'Tasdiqlangan EHF', '1C hujjati o‘chirish'): return 'document'
        if has('Faktura umumiy', 'Miqdor', 'Qator summasi', 'QQS', '1C da EHFga'): return 'amount'
        return 'requisites' if has('Faktura') else 'mxik'
    if row['ehf_status'] in ('sended', 'received'): return 'pending_' + flow
    return 'partial' if code == 'partial' else None


async def read_onec(onec, expected, start, end):
    """To'liq va tashkilotga chegaralangan ro'yxat; xato nol deb olinmaydi."""
    datasets, errors = {}, {}
    if onec.mode != 'live':
        return datasets, {flow: 'Jonli 1C ulanmagan — tekshirilmadi.' for flow in ENTITIES}
    try:
        meta = await onec._metadata()
        org = await onec.organization()
        if not expected or not org or str(org.get('ИНН') or org.get('ПИНФЛ') or '') != expected:
            raise ODataError('1C tashkiloti STIRi tasdiqlanmadi.')
    except (ODataError, ValueError) as e:
        return datasets, {flow: str(e) for flow in ENTITIES}
    for flow, entities in ENTITIES.items():
        records, complete, available = [], True, False
        for entity in entities:
            if entity not in meta['sets']:
                continue
            available = True
            try:
                props = await onec.entity_props(entity)
                if not props or 'Организация_Key' not in props['header']:
                    raise ODataError('Hujjat uchun tashkilot chegarasi tasdiqlanmadi: ' + entity)
                conds = [Cond('Организация_Key', 'eq', Guid(org['Ref_Key'])),
                         Cond('Date', 'ge', DT(datetime.combine(start, datetime.min.time()))),
                         Cond('Date', 'le', DT(datetime.combine(end, datetime.max.time()).replace(microsecond=0)))]
                seen = set()
                for offset in range(0, 20000, 500):
                    page = await onec.t.query(entity, conds, top=500, skip=offset, orderby='Ref_Key')
                    for rec in page:
                        key = rec.get('Ref_Key')
                        if not key or key in seen:
                            raise ODataError('1C sahifalashda takroriy ID. To‘liq tekshirilmadi.')
                        seen.add(key)
                    if any(rec.get('Организация_Key') != org['Ref_Key'] for rec in page):
                        raise ODataError('1C javobidagi tashkilot mos emas.')
                    records.extend(dict(rec, _entity=entity) for rec in page)
                    if len(page) < 500: break
                else:
                    raise ODataError('1C hujjatlari o‘qish chegarasidan oshdi.')
            except ODataError as e:
                complete = False
                errors[flow] = str(e)
        if available and complete:
            try:
                keys = [OneCService.counterparty_of(r) for r in records]
                names, products = {}, {}
                for key in dict.fromkeys(k for k in keys if k):
                    names[key] = await onec.t.get(E_COUNTERPARTY, key) or {}
                for rec in records:
                    for line in (rec.get('Товары') or []) + (rec.get('Услуги') or []):
                        key = line.get('Номенклатура_Key')
                        if key and key not in products:
                            products[key] = await onec.t.get(E_NOMENCLATURE, key) or {}
                datasets[flow] = [candidate(r, names, products) for r in records]
                if any(not c['inn'] or c['amount'] is None or not c['in_date'] or not c['numbers'] for c in datasets[flow]):
                    errors[flow] = '1C hujjatlarining ayrim rekvizitlari to‘liq emas; topilmaganlik tasdiqlanmaydi.'
            except ODataError as e:
                errors[flow] = str(e)
        elif not available:
            errors[flow] = '1C da tegishli xarid/sotuv yoki hisob-faktura obyektlari nashr qilinmagan.'
    return datasets, errors


def candidate(rec, names, products=None):
    cp = names.get(OneCService.counterparty_of(rec)) or {}
    # Faktura raqami/sanasi: kirimda «входящий», sotuvda «исходящий» rekvizit; bo'sh bo'lsa 1C ning o'z raqami qoladi.
    external = next((str(rec[k]).strip() for k in ('НомерВходящегоДокумента', 'НомерИсходящегоДокумента') if str(rec.get(k) or '').strip()), None)
    nums = [external, rec.get('НомерСчетаФактуры'), rec.get('НомерДокументаОснования'), rec.get('Number')]
    external_date = next((day(rec.get(k)) for k in ('ДатаВходящегоДокумента', 'ДатаИсходящегоДокумента', 'ДатаСчетаФактуры') if day(rec.get(k))), None)
    date_value = external_date or day(rec.get('Date'))
    amount = next((rec[k] for k in ('СуммаДокумента', 'СуммаСНДС', 'ИтоговаяСумма', 'Сумма') if rec.get(k) is not None), None)
    try:
        amount = float(amount)
        if not math.isfinite(amount): amount = None
    except (ValueError, TypeError): amount = None
    items = []
    products = products or {}
    for line in (rec.get('Товары') or []) + (rec.get('Услуги') or []):
        product = products.get(line.get('Номенклатура_Key')) or {}
        qty, value, vat = line.get('Количество'), line.get('Сумма'), line.get('СуммаНДС')
        try:
            qty = float(qty)
            value = float(value) if value is not None else None
            vat = float(vat) if vat is not None else None
        except (TypeError, ValueError):
            qty, value, vat = None, None, None
        gross = (value if rec.get('СуммаВключаетНДС') is True else value + vat if value is not None and vat is not None and rec.get('СуммаВключаетНДС') is False else None)
        items.append({'name': product.get('Description') or line.get('Содержание') or '',
                      'ikpu': product.get('КодИКПУ') or product.get('КодИзКлассификатора'),
                      'qty': qty, 'total': gross, 'vat_sum': vat, 'vat_rate': vat_rate(line.get('СтавкаНДС')),
                      # Didox qoralamasi uchun: o'lchov birligi (nomi keyin 1C dan o'qiladi)
                      'unit_key': line.get('ЕдиницаИзмерения_Key') or product.get('ЕдиницаИзмерения_Key')})
    return {'ref': rec['Ref_Key'], 'entity': rec['_entity'], 'number': rec.get('Number'),
            'in_number': nums[0], 'in_date': date_value.isoformat() if date_value else '',
            'date': str(rec.get('Date', ''))[:10], 'own_date': not external_date, 'base': rec.get('ДокументОснование'), 'amount': amount, 'posted': bool(rec.get('Posted')),
            'deleted': bool(rec.get('DeletionMark')), 'inn': str(cp.get('ИНН') or cp.get('ПИНФЛ') or ''),
            'counterparty': cp.get('Description') or '', 'contract_key': rec.get('ДоговорКонтрагента_Key'),
            'external_ids': [str(rec[k]).lower() for k in ('ИдентификаторЭДО', 'ИдентификаторДокументаЭДО', 'ИдентификаторДокумента', 'ИдентификаторСчетаФактуры') if rec.get(k)], 'numbers': [number(v) for v in nums if v], 'items': items}


def _tail(value):
    """1C ning ichki raqami: «0000-000000000592» → «592»."""
    return re.sub(r'\D', '', str(value or '')).lstrip('0')


def _gap(row, c):
    a, b = day(row['date']), day(c['in_date'])
    return abs((a - b).days) if a and b else 9999


def bundles_of(candidates):
    """Bitta bitim = kirim/sotuv hujjati + unga asoslangan schyot-faktura (1C dagi «ДокументОснование»)."""
    groups, refs = [], {}
    for c in sorted(candidates, key=lambda c: bool(c.get('base'))):  # avval asosiy hujjatlar
        group = refs.get(c['base']) if c.get('base') else None
        if group is None:
            group = []
            groups.append(group)
            if not c.get('base'): refs[c['ref']] = group
        group.append(c)
    out = []
    for group in groups:
        live = [c for c in group if not c['deleted']]
        out.append(live or group)  # o'chirishga belgilangan nusxa faol hujjatga aralashmaydi
    return out


def assign(rows, bundles, strict=False):
    """Har bir EHF ga o'z bitimi: ishonchli belgilardan boshlab, bitta 1C hujjati bitta EHF ga.
    Qaytadi: ({row id: [1C hujjatlari]}, band bitimlar indekslari). strict — faqat aniq belgilar bo'yicha."""
    found, used = {}, set()
    by_inn = {}
    for i, b in enumerate(bundles):
        for inn in {c['inn'] for c in b}: by_inn.setdefault(inn, []).append(i)

    def money(row, c): return c['amount'] is not None and abs(c['amount'] - row['amount']) <= .01
    def numbered(row, c): return bool(number(row['number'])) and number(row['number']) in c['numbers']
    def linked(row, c): return bool(row.get('roaming_id')) and str(row['roaming_id']).lower() in c.get('external_ids', [])
    def own(row, c): return row.get('flow') == 'out' and bool(_tail(row['number'])) and _tail(row['number']) == _tail(c['number'])
    def other_number(b): return any(c.get('in_number') for c in b)

    def run(score, everywhere=False):
        """score(row, bundle) → tartib kaliti yoki None; eng yaxshi juftliklar birinchi band qilinadi."""
        pairs = []
        for r in rows:
            if r['id'] in found: continue
            for i in (range(len(bundles)) if everywhere else by_inn.get(r['counterparty_inn'], []) if r['counterparty_inn'] else []):
                if i in used: continue
                key = score(r, bundles[i])
                if key is not None: pairs.append((key, r['date'], r['id'], i, r))
        for _, _, rid, i, r in sorted(pairs, key=lambda x: x[:4]):
            if rid in found or i in used: continue
            found[rid] = list(bundles[i]); used.add(i)

    def near(b, r): return min(_gap(r, c) for c in b)
    def exact(r, c): return money(r, c) and _gap(r, c) == 0

    run(lambda r, b: 0 if any(linked(r, c) for c in b) else None, everywhere=bool([r for r in rows if r.get('roaming_id')]))
    run(lambda r, b: 0 if any(numbered(r, c) for c in b) and any(exact(r, c) for c in b) else None)
    run(lambda r, b: (not any(money(r, c) for c in b), near(b, r)) if any(numbered(r, c) for c in b) and near(b, r) <= 366 else None)
    # Raqam yozilmagan yoki 1C ning o'z raqami: STIR + sana + summa
    run(lambda r, b: (not any(own(r, c) for c in b), other_number(b)) if any(exact(r, c) for c in b) else None)
    if not strict:
        # 1C ga boshqa kunda kiritilgan: summa va kontragent bir xil, begona raqam yozilmagan
        run(lambda r, b: (not any(own(r, c) for c in b), near(b, r))
            if any(money(r, c) for c in b) and not other_number(b)
            and near(b, r) <= (45 if any(own(r, c) for c in b) else 15) else None)
        # Sotuv raqami bir xil, summasi boshqa
        run(lambda r, b: near(b, r) if any(own(r, c) for c in b) and not other_number(b) and near(b, r) <= 45 else None)
    # Kontragent boshqa kiritilgan: raqam va summa birga mos bo'lsagina (raqamning o'zi tasodifan takrorlanadi)
    run(lambda r, b: near(b, r) if any(numbered(r, c) and money(r, c) for c in b) and near(b, r) <= 45 else None, everywhere=True)
    # Shu raqam va sana bilan yana kiritilgan hujjat — takror; yashirilmaydi
    for r in rows:
        for i in by_inn.get(r['counterparty_inn'], []) if r['id'] in found and r['counterparty_inn'] else []:
            if i not in used and any(numbered(r, c) and _gap(r, c) == 0 for c in bundles[i]):
                found[r['id']] += bundles[i]; used.add(i)
    return found, used


def header_diffs(row, matches):
    """(farqlar, izohlar). Izoh — e'tibor talab qilmaydigan ma'lumot, masalan 1C ning o'z raqami."""
    diffs, notes = [], []
    n = number(row['number'])
    known = any(n and n in c['numbers'] for c in matches)
    for c in matches:
        ours = (day(c['in_date']) is not None and c['in_date'] == row['date'])
        if c.get('in_number') and n not in c['numbers']:
            # Sherik hujjatda yoki 1C raqamida to'g'ri raqam bo'lsa — faqat izoh
            right = known or row.get('flow') == 'out' and _tail(row['number']) and _tail(row['number']) in {_tail(c['number']), _tail(c['in_number'])}
            (notes if right else diffs).append('Faktura raqami farqli: 1C da ' + str(c['in_number']))
        if not ours:
            if c.get('own_date') and any(o['in_date'] == row['date'] for o in matches):
                notes.append('1C ga kiritilgan sana: ' + c['in_date'])
            else:
                diffs.append('Faktura sanasi farqli: ' + c['in_date'])
        if c['amount'] is None or abs(c['amount'] - row['amount']) > .01: diffs.append('Faktura umumiy summasi farqli.')
        if not c['inn'] or c['inn'] != row['counterparty_inn']: diffs.append('Kontragent STIRi farqli yoki 1C da tasdiqlanmagan.')
    if matches and not known and not any(c.get('in_number') for c in matches) and _tail(matches[0]['number']) != _tail(row['number']):
        notes.append('1C dagi raqami: ' + str(matches[0]['number'] or '—'))
    return list(dict.fromkeys(diffs)), list(dict.fromkeys(notes))


def matching(row, candidates):
    """Bitta faktura uchun moslik (1C qoralamasidan oldingi dublikat tekshiruvi ham shundan foydalanadi)."""
    groups = bundles_of(candidates)
    live = [b for b in groups if not b[0]['deleted']]
    found = assign([row], live)[0].get(row['id']) or assign([row], [b for b in groups if b[0]['deleted']])[0].get(row['id']) or []
    return found, header_diffs(row, found)[0]


def _item_key(v):
    # «4×2×0.57» va «4x2x0,57» bir xil; bo'shliqlar ahamiyatsiz
    return re.sub(r'\s+', '', str(v or '').replace('×', 'x').replace('х', 'x').replace(',', '.')).casefold()


def _same_numbers(a, b):
    return all(x is not None and y is not None and abs(x - y) <= tol
               for x, y, tol in [(a.get('qty'), b.get('qty'), .000001), (a.get('total'), b.get('total'), .02)])


def _item_choices(item, target, remaining):
    """EHF qatoriga 1C qatorini topish: nom → nom boshi (1C dagi «-145» kabi qo'shimcha) → MXIK.
    Bir nechta nomzod bo'lsa, miqdor va summa bilan toraytiriladi."""
    key = _item_key(item['name'])
    steps = [lambda o: _item_key(o['name']) == key,
             lambda o: key and (_item_key(o['name']).startswith(key) or key.startswith(_item_key(o['name']) or '\0')),
             lambda o: item.get('ikpu') and o.get('ikpu') == item['ikpu']]
    for test in steps:
        choices = [i for i in remaining if test(target[i])]
        if len(choices) > 1:
            choices = [i for i in choices if _same_numbers(item, target[i])] or choices
        if choices:
            return choices
    return []


def compare_items(row, candidate):
    """Tasdiqlangan farq va moslashtirishdagi noaniqlik alohida qaytadi."""
    if not candidate.get('items') or not row['items']:
        return [], ['Tovar qatorlari to‘liq tekshirilmadi (1C yoki EHF tafsiloti yetishmaydi).']
    target = candidate['items']
    remaining = list(range(len(target)))
    diffs, warnings = [], []
    unresolved = False
    for item in row['items']:
        choices = _item_choices(item, target, remaining)
        if len(choices) != 1:
            warnings.append('Tovar nomi/MXIK bo‘yicha aniq moslik topilmadi: ' + item['name'])
            unresolved = True
            continue
        i = choices[0]
        remaining.remove(i)
        other = target[i]
        if item.get('ikpu') and other.get('ikpu') and item['ikpu'] != other['ikpu']:
            diffs.append('MXIK farqli: ' + item['name'])
        for key, label, tolerance in [('qty', 'Miqdor', .000001), ('total', 'Qator summasi', .02), ('vat_sum', 'QQS summasi', .02)]:
            a, b = item.get(key), other.get(key)
            if a is None or b is None:
                warnings.append(label + ' to‘liq tekshirilmadi: ' + item['name'])
            elif abs(a - b) > tolerance:
                diffs.append(label + ' farqli: ' + item['name'])
    if remaining:
        if unresolved:
            warnings.append('1C qatorlari EHF bilan to‘liq moslashtirilmadi; qo‘shimcha tovar borligi hali tasdiqlanmagan.')
        else:
            diffs.append('1C da EHFga moslashtirilmagan qo‘shimcha tovar qatorlari bor.')
    return diffs, warnings


def item_diffs(row, matches):
    candidates = [c for c in matches if c.get('items')]
    if not candidates:
        return [], ['1C da tovar qatorlari tekshirilmadi.']
    comparisons = [compare_items(row, c) for c in candidates]
    return tuple(list(dict.fromkeys(d for comparison in comparisons for d in comparison[i])) for i in (0, 1))


async def reconcile(invoices, onec, expected, date_from='', date_to=''):
    rows = [base_row(inv) for inv in invoices]
    dates = [day(r['date']) for r in rows if day(r['date'])]
    start = day(date_from) or (min(dates) if dates else None)
    end = day(date_to) or (max(dates) if dates else None)
    warnings = list(getattr(invoices, 'warnings', []))
    if start and end:
        # Kiritilgan sana va EHF sanasi turli oylarda bo'lsa ham shu yil ichida topiladi.
        datasets, errors = await read_onec(onec, expected, date(start.year, 1, 1) - timedelta(days=45), date(end.year, 12, 31) + timedelta(days=45))
    else:
        datasets, errors = {}, {flow: '1C ro‘yxatini tekshirish uchun sana davrini tanlang.' for flow in ENTITIES}
    groups, found, used, replaced = {}, {}, {}, set()
    for flow, candidates in datasets.items():
        groups[flow] = bundles_of(candidates)
        live = [b for b in groups[flow] if not b[0]['deleted']]
        dead = [b for b in groups[flow] if b[0]['deleted']]
        active = [r for r in rows if r['flow'] == flow and r['ehf_status'] in ACTIVE]
        pairs, taken = assign(active, live)
        pairs.update(assign([r for r in active if r['id'] not in pairs], dead)[0])
        # O'chirilgan EHF: uning 1C hujjati amaldagi fakturaga tegishli bo'lsa — almashtirilgan, xato emas
        gone = [r for r in rows if r['flow'] == flow and r['ehf_status'] in DELETED]
        free = [b for i, b in enumerate(live) if i not in taken]
        alerts, alert_used = assign(gone, free, strict=True)
        rest = [r for r in gone if r['id'] not in alerts]
        for r in rest:
            owner = assign([r], [b for i, b in enumerate(live) if i in taken], strict=True)[0].get(r['id'])
            if owner: pairs[r['id']] = owner; replaced.add(r['id'])
        pairs.update(alerts)
        found[flow] = pairs
        used[flow] = {id(live[i]) for i in taken} | {id(free[i]) for i in alert_used}
    for row in rows:
        st, flow = row['ehf_status'], row['flow']
        if st not in ACTIVE | DELETED:
            result(row, 'skipped', 'ignored', 'EHF holati bo‘yicha 1C sverkaga kiritilmagan')
            continue
        if flow not in datasets:
            result(row, 'unchecked', 'unchecked', errors.get(flow, '1C tekshirilmadi.'))
            continue
        matches = found[flow].get(row['id'], [])
        diffs, row['notes'] = header_diffs(row, matches)
        if st in DELETED:
            if row['id'] in replaced: result(row, 'deleted_replaced', 'ignored', 'EHF o‘chirilgan; 1C hujjati boshqa amaldagi fakturaga tegishli', matches)
            elif matches: result(row, 'deleted_in_1c', 'discrepancy', '🔴 EHF o‘chirilgan, 1C da faol hujjat bor', matches, diffs)
            elif flow in errors: result(row, 'unchecked', 'unchecked', errors[flow])
            else: result(row, 'deleted_absent', 'ignored', 'EHF o‘chirilgan; 1C da faol mos hujjat topilmadi')
        elif not matches:
            if flow in errors:
                result(row, 'unchecked', 'unchecked', errors[flow])
            else:
                if row['amount'] <= 0:  # 1C da bu «Корректировка» hujjati bo'ladi, u solishtirilmaydi
                    result(row, 'correction', 'unchecked', '⚪ Tuzatuvchi faktura (summasi 0 yoki manfiy) — 1C dagi tuzatishni qo‘lda tekshiring')
                else:
                    result(row, 'missing', 'new', '🟡 1C da topilmadi')
        else:
            if any(c['deleted'] for c in matches): diffs.append('1C hujjati o‘chirishga belgilangan.')
            product_diffs, product_warnings = item_diffs(row, matches)
            diffs.extend(product_diffs)
            if row.get('parse_error'): product_warnings.append(row['parse_error'])
            row['comparison_warnings'] = list(dict.fromkeys(product_warnings))
            if any(v > 1 for v in Counter(c['entity'] for c in matches).values()): diffs.append('Bir turdagi bir nechta mos hujjat: qo‘lda tekshirish kerak.')
            if st == 'signed' and any(not c['posted'] for c in matches): diffs.append('Tasdiqlangan EHF uchun 1C hujjati qoralama holatida.')
            if diffs:
                result(row, 'differences', 'discrepancy', '🔴 Rekvizitlarda farq bor', matches, diffs)
            elif product_warnings:
                result(row, 'partial', 'unchecked', '🟠 Rekvizitlar mos; tovarlar to‘liq tekshirilmadi', matches)
            else:
                result(row, 'matched', 'duplicate', '🟢 1C bilan mos', matches)
    # Teskari nazorat: EHFda umuman ko'rinmagan 1C hujjatlari.
    for flow, bundles in groups.items():
        skipped = [r for r in rows if r['flow'] == flow and r['reconcile'] == 'skipped']
        for bundle in bundles:
            c = bundle[0]
            if c['amount'] is None or c['deleted'] or id(bundle) in used[flow] or not start <= (day(c['in_date']) or date.min) <= end:
                continue
            if any(r['counterparty_inn'] == c['inn'] and r['date'] == c['in_date'] and number(r['number']) in c['numbers'] for r in skipped):
                continue
            synthetic = {'id': c['entity'] + c['ref'], 'number': c['in_number'] or c['number'] or '', 'date': c['in_date'],
                         'total': c['amount'] if c['amount'] is not None else 0, 'flow': flow, 'counterparty_inn': c['inn'], 'counterparty_name': c['counterparty']}
            r = base_row(synthetic)
            r.update(source_id=None, ehf_status='onec_only', ehf_status_label='EHF ro‘yxatida yo‘q', entity=c['entity'])
            result(r, 'onec_only', 'discrepancy', '🟠 1C da bor, yuklangan EHF ro‘yxatida topilmadi', bundle)
            refused = next((x for x in skipped if x['counterparty_inn'] == c['inn'] and abs(x['amount'] - c['amount']) <= .01 and _gap(x, c) <= 15), None)
            if refused: r['notes'] = [f"Shu kontragent va summada «{refused['ehf_status_label']}» holatidagi EHF bor: № {refused['number']} · {refused['date']}"]
            rows.append(r)
    warnings.extend(dict.fromkeys(errors.values()))
    return rows, {'counts': dict(Counter(r['reconcile'] for r in rows)), 'warnings': warnings,
                  'period': {'from': start.isoformat(), 'to': end.isoformat()} if start and end else None,
                  'coverage': {flow: flow in datasets for flow in ENTITIES}}
