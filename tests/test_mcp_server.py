"""Claude MCP serveri: sun'iy 1C bilan faqat o'qish vositalari (haqiqiy 1C chaqirilmaydi)."""
import asyncio

import pytest

import core
import db
import mcp_server as m
import services_business as b
from tests.test_business import OneC, clean_business, live  # noqa: F401 — fixture'lar


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean_mcp():
    m.LAST.clear(); m.STATE.update(running=False, wake=None, ready={})
    yield
    m.LAST.clear(); m.STATE.update(running=False, wake=None, ready={})


def test_tools_are_registered_read_only():
    tools = run(m.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {'firmalar_royxati', 'biznes_holati', 'qarzlar', 'ombor', 'hujjatlar', 'hujjat', 'tovar_kartochkasi'}
    assert all(t.annotations.readOnlyHint and not t.annotations.destructiveHint for t in tools)


def test_overview_and_debts_from_synthetic_1c(live):
    firms = run(m.firmalar_royxati())
    assert any(f['firma_id'] == 1 for f in firms)
    d = run(m.biznes_holati(1))
    assert d['bank'] == 1000 and d['kassa'] == 20 and d['foyda_zarar']['profit'] == 300
    assert d['qarzlar_jami'][m.SIDES['receivable']] == 300_000_000
    q = run(m.qarzlar(1, tomoni='receivable', limit=1))
    assert q['jami_soni'] == 2 and q['qisqartirildi'] and q['qatorlar'][0]['summa'] == 150_000_000
    assert run(m.qarzlar(1, qidiruv='cp3'))['qatorlar'][0]['yosh_usuli'] == 'FIFO'
    s = run(m.ombor(1))
    assert s['jami_qiymat'] == 500 and s['qatorlar'][0]['miqdor'] == 4
    # Faqat GET: soxta transport boshqa metodda assert bilan yiqiladi
    assert all(c[0] == 'GET' for c in live.t.calls)


def test_firm_allowlist_and_bad_side(live, monkeypatch):
    monkeypatch.setenv('BUXGALTER_MCP_FIRMS', '999')
    assert run(m.firmalar_royxati()) == []
    with pytest.raises(ValueError, match='ruxsat'):
        run(m.biznes_holati(1))
    assert not live.t.calls
    monkeypatch.delenv('BUXGALTER_MCP_FIRMS')
    with pytest.raises(ValueError):
        run(m.qarzlar(1, tomoni='hammasi'))


def test_mcp_session_is_not_stored(live):
    run(m.biznes_holati(1))
    assert not any(sid.startswith('mcp_') for sid in core.SESSIONS)


def test_warmup_preloads_allowed_firm(live, monkeypatch):
    monkeypatch.setenv('BUXGALTER_MCP_FIRMS', '1')
    async def go():
        async with m.warmup(m.mcp):
            for _ in range(50):
                if b.CACHE: break
                await asyncio.sleep(0.01)
    run(go())
    assert b.CACHE and all(c[0] == 'GET' for c in live.t.calls)


def test_background_snapshot_is_served_without_1c_calls(live):
    run(m.refresh_firm(1))
    live.t.calls.clear()
    m.STATE['running'] = True
    assert run(m.ombor(1))['jami_qiymat'] == 500 and not live.t.calls
    d = run(m.biznes_holati(1))
    assert d['bank'] == 1000 and d['malumot_vaqti'] and not live.t.calls


def test_other_period_reads_only_turnovers(live):
    run(m.refresh_firm(1))
    live.t.calls.clear()
    first = (b.TZ and __import__('datetime').datetime.now(b.TZ).date().replace(day=1))
    prev_end = (first - __import__('datetime').timedelta(days=1))
    d = run(m.biznes_holati(1, prev_end.replace(day=1).isoformat(), prev_end.isoformat()))
    assert d['foyda_davri']['to'] == prev_end.isoformat() and d['bank'] == 1000
    assert any('DrCrTurnovers' in str(c[1]) for c in live.t.calls)
    assert not any('Balance' in str(c[1]) or 'RecordsWithExtDimensions' in str(c[1]) for c in live.t.calls)


def test_waits_politely_while_first_load_runs(live):
    m.STATE['running'] = True
    async def go():
        m.STATE['ready'][1] = asyncio.Event()
        orig = asyncio.wait_for
        async def fast(aw, t): return await orig(aw, 0.01)
        m.asyncio.wait_for, saved = fast, m.asyncio.wait_for
        try: await m.ombor(1)
        finally: m.asyncio.wait_for = saved
    with pytest.raises(ValueError, match='yuklanmoqda'):
        run(go())


def test_search_ignores_cyrillic_latin_x_and_spaces():
    assert m.matches(m.norm('АПвПу 1x150'), 'АПвПу 1х150мк/25') and not m.matches(m.norm('1x240'), 'АПвПу 1х150')


def test_busy_1c_lock_gives_clear_message(live):
    async def go():
        lock = b.LOCKS.setdefault(1, asyncio.Lock())
        await lock.acquire()
        try: await m.wait_free(1, seconds=0.1)
        finally: lock.release()
    with pytest.raises(ValueError, match='fonda yangilanmoqda'):
        run(go())
    assert not live.t.calls
