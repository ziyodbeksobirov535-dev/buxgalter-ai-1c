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


def test_tools_are_registered_read_only():
    tools = run(m.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {'firmalar_royxati', 'biznes_holati', 'qarzlar', 'ombor', 'hujjatlar', 'hujjat'}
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
