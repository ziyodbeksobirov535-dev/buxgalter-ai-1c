"""E-DOCS fakturasi → 1C qoralamasi: tor yozish eshigi va tayyorlash mantiqi (faqat sun'iy ma'lumot)."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import core
import db
import main
import services_1c as s1c
import services_onec_draft as od

ORG, OWN_INN = 'org-1', '300000001'
CP, CP_INN = 'cp-1', '300000002'
NOM_A, NOM_B, NOM_C = 'nom-a', 'nom-b', 'nom-c'
ACC = {'СчетУчета_Key': 'acc-10', 'СчетУчетаНДС_Key': 'acc-4410', 'СпособУчетаНДС': 'ПринимаетсяКВычету'}


def seed():
    return {
        s1c.E_ORG: [{'Ref_Key': ORG, 'ИНН': OWN_INN, 'DeletionMark': False, 'Description': 'Sinov MChJ'}],
        s1c.E_COUNTERPARTY: [{'Ref_Key': CP, 'ИНН': CP_INN, 'DeletionMark': False, 'Description': 'Yetkazuvchi'}],
        s1c.E_CONTRACT: [{'Ref_Key': 'ctr-1', 'Owner_Key': CP, 'Организация_Key': ORG, 'ВидДоговора': 'СПоставщиком',
                          'DeletionMark': False, 'Description': 'Shartnoma 1'}],
        s1c.E_NOMENCLATURE: [
            {'Ref_Key': NOM_A, 'Description': 'Кабель ВВГ 3х2,5', 'КодИКПУ': '11111111111111111', 'DeletionMark': False,
             'ЕдиницаИзмерения_Key': 'unit-m'},
            {'Ref_Key': NOM_B, 'Description': 'Кабель ВВГ 3х4', 'КодИКПУ': '22222222222222222', 'DeletionMark': False},
            {'Ref_Key': NOM_C, 'Description': 'Кабель ВВГ 3х6', 'КодИКПУ': '22222222222222222', 'DeletionMark': False}],
        s1c.E_PURCHASE: [{'Ref_Key': 'tpl-1', 'Number': 'T-1', 'Date': '2026-11-01T10:00:00', 'Posted': True,
                          'DeletionMark': False, 'Организация_Key': ORG, 'Контрагент_Key': CP,
                          'ДоговорКонтрагента_Key': 'ctr-1', 'ВидОперации': 'Товары', 'Склад_Key': 'wh-1',
                          'СчетУчетаРасчетовСКонтрагентом_Key': 'acc-6010', 'НомерВходящегоДокумента': 'OLD-1',
                          'ДатаВходящегоДокумента': '2026-11-01T00:00:00', 'СуммаДокумента': 50.0,
                          'Товары': [{'Номенклатура_Key': NOM_A, 'Количество': 1, 'Сумма': 50, 'СтавкаНДС': 'НДС12',
                                      'СуммаНДС': 5.36, **ACC}]}],
    }


def onec():
    t = s1c.DemoOData()
    t.db = seed()
    return s1c.OneCService(t, OWN_INN)


def row(**kw):
    base = {'id': 'e-1', 'kind': 'ehf', 'flow': 'in', 'source_id': 'src-1', 'number': 'F-77', 'date': '2026-12-01',
            'amount': 300.0, 'counterparty_inn': CP_INN, 'counterparty_name': 'Yetkazuvchi', 'ehf_status': 'signed',
            'reconcile': 'missing', 'roaming_id': '', 'parse_error': None,
            'items': [{'name': 'ВВГ 3x2.5', 'ikpu': '11111111111111111', 'qty': 2, 'total': 112.0, 'vat_rate': 12.0, 'vat_sum': 12.0},
                      {'name': 'Boshqa nom', 'ikpu': '22222222222222222', 'qty': 1, 'total': 188.0, 'vat_rate': 12.0, 'vat_sum': 20.14}]}
    base.update(kw)
    return base


SETTINGS = {'inn': OWN_INN}


# ---------------------------------------------------------------- yozish eshigi (HttpOData._send)
def http(calls):
    def handler(request):
        calls.append((request.method, request.url.path, request.content))
        return httpx.Response(201, json={'Ref_Key': 'new-1', 'Number': 'N-1', 'Posted': False})
    t = s1c.HttpOData('https://example.test/base', 'u', 'p')
    t.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return t


def test_general_write_lock_stays_closed():
    assert s1c.WRITES_ENABLED is False
    calls = []
    t = http(calls)
    with pytest.raises(s1c.ODataError, match='yopiq'):
        asyncio.run(t.create(s1c.E_PURCHASE, {'Posted': False}))
    assert calls == []


def test_draft_scope_allows_exactly_one_unposted_post():
    calls = []
    t = http(calls)

    async def go():
        with s1c.draft_scope(s1c.E_PURCHASE):
            await t.create(s1c.E_PURCHASE, {'Posted': False, 'DeletionMark': False})
            with pytest.raises(s1c.ODataError):  # ikkinchisi — yo'q
                await t.create(s1c.E_PURCHASE, {'Posted': False})
    asyncio.run(go())
    assert len(calls) == 1 and calls[0][0] == 'POST' and calls[0][1].endswith(s1c.E_PURCHASE)


@pytest.mark.parametrize('entity,body', [
    (s1c.E_PURCHASE, {'Posted': True}),                       # o'tkazilgan — yo'q
    (s1c.E_PURCHASE, {}),                                     # Posted ko'rsatilmagan — yo'q
    (s1c.E_PURCHASE, {'Posted': False, 'Ref_Key': 'x'}),      # mavjudini qayta yozish — yo'q
    (s1c.E_PURCHASE, {'Posted': False, 'DeletionMark': True}),
    (s1c.E_SALES, {'Posted': False}),                         # scope boshqa hujjat uchun
    (s1c.E_BANK_IN, {'Posted': False}),
])
def test_draft_scope_rejects_everything_else(entity, body):
    calls = []
    t = http(calls)

    async def go():
        with s1c.draft_scope(s1c.E_PURCHASE):
            with pytest.raises(s1c.ODataError):
                await t.create(entity, body)
    asyncio.run(go())
    assert calls == []


def test_draft_scope_blocks_post_action_patch_and_batch():
    calls = []
    t = http(calls)

    async def go():
        with s1c.draft_scope(s1c.E_SALES):
            for coro in (t._request('POST', f"{s1c.E_SALES}(guid'abc')/Post", json={'Posted': False}),
                         t.patch(s1c.E_SALES, 'abc', {'Posted': False}),
                         t._request('POST', '$batch', json={'Posted': False}),
                         t._request('DELETE', f"{s1c.E_SALES}(guid'abc')")):
                with pytest.raises(s1c.ODataError):
                    await coro
    asyncio.run(go())
    assert calls == []
    with pytest.raises(s1c.ODataError):
        with s1c.draft_scope(s1c.E_COUNTERPARTY):
            pass


# ---------------------------------------------------------------- tayyorlash va yaratish
def test_draftable_only_missing_active_ehf():
    assert od.draftable(row()) == ''
    assert od.draftable(row(reconcile='matched'))
    assert od.draftable(row(reconcile='unchecked'))
    assert od.draftable(row(ehf_status='rejected'))
    assert od.draftable(row(parse_error='x'))
    assert od.draftable(row(kind='bank'))


def test_prepare_matches_nomenclature_and_create_posts_unposted_draft():
    svc = onec()
    p = asyncio.run(od.prepare(row(), SETTINGS, svc))
    assert p['ready'] and p['problems'] == []
    a, b = p['lines']
    assert a['nom_key'] == NOM_A and a['vat_code'] == 'НДС12'
    assert b['nom_key'] == '' and {o['key'] for o in b['options']} == {NOM_B, NOM_C}
    with pytest.raises(od.DraftError, match='tanlanmagan'):
        od.build_body(p)
    res = asyncio.run(od.create(p, row(), SETTINGS, svc, {'1': NOM_C}))
    doc = next(d for d in svc.t.db[s1c.E_PURCHASE] if d['Ref_Key'] == res['ref'])
    assert doc['Posted'] is False and doc['DeletionMark'] is False
    assert doc['Организация_Key'] == ORG and doc['Контрагент_Key'] == CP and doc['ДоговорКонтрагента_Key'] == 'ctr-1'
    assert doc['НомерВходящегоДокумента'] == 'F-77' and doc['Date'].startswith('2026-12-01')
    assert doc['СуммаДокумента'] == 300.0 and doc['Склад_Key'] == 'wh-1'
    assert [ln['Номенклатура_Key'] for ln in doc['Товары']] == [NOM_A, NOM_C]
    assert doc['Товары'][0]['СчетУчета_Key'] == 'acc-10' and doc['Товары'][0]['Цена'] == 56.0
    assert doc['Товары'][0]['ЕдиницаИзмерения_Key'] == 'unit-m'
    # endi 1C da bor — qayta tayyorlash dublikat deb to'xtaydi
    with pytest.raises(od.DraftError, match='o‘xshash'):
        asyncio.run(od.prepare(row(), SETTINGS, svc))


def test_choice_must_be_one_of_options():
    p = asyncio.run(od.prepare(row(), SETTINGS, onec()))
    with pytest.raises(od.DraftError):
        od.build_body(p, {'1': NOM_A})


def test_nothing_is_created_for_missing_counterparty_contract_or_wrong_org():
    svc = onec()
    with pytest.raises(od.DraftError, match='kontragent yaratmaydi'):
        asyncio.run(od.prepare(row(counterparty_inn='399999999'), SETTINGS, svc))
    with pytest.raises(od.DraftError, match='STIRi'):
        asyncio.run(od.prepare(row(), {'inn': '399999998'}, svc))
    svc.t.db[s1c.E_CONTRACT] = []
    svc.t.db[s1c.E_PURCHASE][0]['ДоговорКонтрагента_Key'] = ''
    with pytest.raises(od.DraftError, match='shartnoma'):
        asyncio.run(od.prepare(row(), SETTINGS, svc))
    assert len(svc.t.db[s1c.E_PURCHASE]) == 1 and len(svc.t.db[s1c.E_COUNTERPARTY]) == 1


def test_unknown_item_blocks_and_existing_doc_is_detected():
    svc = onec()
    p = asyncio.run(od.prepare(row(items=[{'name': 'Yo‘q tovar', 'ikpu': '99999999999999999', 'qty': 1,
                                           'total': 300.0, 'vat_rate': 12.0, 'vat_sum': 32.14}]), SETTINGS, svc))
    assert not p['ready'] and any('dastur yaratmaydi' in x for x in p['problems'])
    svc.t.db[s1c.E_PURCHASE][0].update(НомерВходящегоДокумента='F-77', ДатаВходящегоДокумента='2026-12-01T00:00:00',
                                        СуммаДокумента=300.0)
    with pytest.raises(od.DraftError, match='o‘xshash'):
        asyncio.run(od.prepare(row(), SETTINGS, svc))


def test_sales_draft_uses_sales_entity():
    svc = onec()
    svc.t.db[s1c.E_CONTRACT][0]['ВидДоговора'] = 'СПокупателем'
    svc.t.db[s1c.E_SALES] = [dict(svc.t.db.pop(s1c.E_PURCHASE)[0], Ref_Key='tpl-s', ДоговорКонтрагента_Key='')]
    p = asyncio.run(od.prepare(row(flow='out'), SETTINGS, svc))
    res = asyncio.run(od.create(p, row(flow='out'), SETTINGS, svc, {'1': NOM_B}))
    doc = next(d for d in svc.t.db[s1c.E_SALES] if d['Ref_Key'] == res['ref'])
    assert doc['Posted'] is False and doc['Товары'][1]['Номенклатура_Key'] == NOM_B


# ---------------------------------------------------------------- endpointlar
def _client(role='owner', enabled=True):
    try:
        user = db.create_user('synthetic-' + role, 'synthetic-password', role, firm_ids=[1])
    except db.DBError:
        user = next(u for u in db.list_users() if u['username'] == 'synthetic-' + role)
    db.update_firm(1, {'inn': OWN_INN, 'onec_drafts_enabled': enabled})
    s = core.get_session(core.session_id(user['id'], 1), 1)
    s.didox, s.didox_source = [row()], 'E-DOCS API (kirim va chiqim EHF)'
    client = TestClient(main.app, base_url='http://127.0.0.1:8000')
    client.post('/api/auth/login', json={'username': 'synthetic-' + role, 'password': 'synthetic-password'})
    return client


def test_endpoint_flow_once_and_unknown_is_not_resent(monkeypatch):
    svc = onec()
    monkeypatch.setattr(core, 'onec_for', lambda session: svc)
    with _client() as client:
        r = client.post('/api/onec/drafts/e-1/prepare')
        assert r.status_code == 200 and 'header' not in r.json() and r.json()['ready']
        rev = r.json()['revision']
        assert client.post('/api/onec/drafts/e-1/create', json={'revision': 'b' * 16, 'confirm': True}).status_code == 409
        assert client.post('/api/onec/drafts/e-1/create', json={'revision': rev, 'confirm': True}).status_code == 400
        r = client.post('/api/onec/drafts/e-1/create', json={'revision': rev, 'confirm': True, 'choices': {'1': NOM_B}})
        assert r.status_code == 200 and r.json()['draft']['status'] == 'created'
        assert client.post('/api/onec/drafts/e-1/prepare').json()['existing']['source_id'] == 'src-1'
    audit = [a['action'] for a in db.list_audit(firm_id=1)]
    assert 'onec_draft' in audit

    async def broken(*a, **k):
        raise od.DraftError('timeout', 502, rejected=False)
    monkeypatch.setattr(od, 'create', broken)
    with TestClient(main.app, base_url='http://127.0.0.1:8000') as client:
        client.post('/api/auth/login', json={'username': 'synthetic-owner', 'password': 'synthetic-password'})
        s = next(v for v in core.SESSIONS.values() if v.firm_id == 1)
        s.didox = [row(id='e-2', source_id='src-2', number='F-78', date='2026-12-05', amount=600.0,
                       items=[dict(i, qty=i['qty'] * 2, total=i['total'] * 2) for i in row()['items']])]
        rev = client.post('/api/onec/drafts/e-2/prepare').json()['revision']
        r = client.post('/api/onec/drafts/e-2/create', json={'revision': rev, 'confirm': True, 'choices': {'1': NOM_B}})
        assert r.status_code == 502 and db.ehf_draft(1, 'src-2')['status'] == 'unknown'
        assert client.post('/api/onec/drafts/e-2/prepare').json()['existing']['status'] == 'unknown'


def test_endpoint_requires_setting_role_and_real_ehf():
    with _client(enabled=False) as client:
        assert client.post('/api/onec/drafts/e-1/prepare').status_code == 403
    with _client(role='viewer') as client:
        assert client.post('/api/onec/drafts/e-1/prepare').status_code == 403
    with _client() as client:
        s = next(v for v in core.SESSIONS.values() if v.firm_id == 1)
        s.didox_source = 'Didox (demo)'
        assert client.post('/api/onec/drafts/e-1/prepare').status_code == 400


def test_only_administrator_toggles_onec_drafts():
    user = db.create_user('synthetic-acc', 'synthetic-password', 'accountant', firm_ids=[1])
    with TestClient(main.app, base_url='http://127.0.0.1:8000') as client:
        client.post('/api/auth/login', json={'username': 'synthetic-acc', 'password': 'synthetic-password'})
        assert client.put('/api/firms/1', json={'onec_drafts_enabled': True}).status_code == 403
    assert db.get_firm(1)['onec_drafts_enabled'] is False


def test_same_sale_with_other_date_is_duplicate():
    """1C da sotuv 30.11 da «0000-000000000592» bo'lib kiritilgan, EHF 02.12 «592» — qoralama yaratilmaydi."""
    svc = onec()
    svc.t.db[s1c.E_CONTRACT][0]['ВидДоговора'] = 'СПокупателем'
    tpl = svc.t.db.pop(s1c.E_PURCHASE)[0]
    svc.t.db[s1c.E_SALES] = [dict(tpl, Ref_Key='s-592', Number='0000-000000000592', Date='2026-11-28T14:00:00',
                                  СуммаДокумента=999.0, НомерВходящегоДокумента=None, ДатаВходящегоДокумента=None)]
    with pytest.raises(od.DraftError, match='o‘xshash'):
        asyncio.run(od.prepare(row(flow='out', number='592'), SETTINGS, svc))
    svc.t.db[s1c.E_SALES][0].update(Number='0000-000000000500', СуммаДокумента=300.0)  # summa mos
    with pytest.raises(od.DraftError, match='o‘xshash'):
        asyncio.run(od.prepare(row(flow='out', number='592'), SETTINGS, svc))
