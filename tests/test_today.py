"""☀️ «Bugun» ro'yxati: qilinadigan ishlar saqlangan natijadan (o'ylab topilgan ma'lumot, 1C ga so'rovsiz)."""
import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

import core
import db
import services_today
from services_ehf import base_row, issue_of, result
from services_vipiska import BankRow, Statement
from tests.conftest import DEMO_FIRM
from tests.test_dashboard import client

NOW = datetime(2026, 5, 20, 9, tzinfo=timezone.utc)


def row(n, code, flow="in", st="signed", diffs=(), status="new", amount=100.0):
    r = base_row({"id": str(n), "number": str(n), "date": "2026-05-01", "total": amount, "flow": flow, "ehf_status": st, "items": []})
    return result(r, code, status, code, diffs=diffs)


def session_with(rows, loaded=NOW):
    db.update_firm(DEMO_FIRM, {"edocs_enabled": True})
    s = core.get_session("today", DEMO_FIRM)
    s.didox, s.didox_source = rows, "E-DOCS API"
    s.analyzed_with.update(didox=core.onec_fingerprint(DEMO_FIRM), didox_ver=core.EHF_ANALYSIS_VERSION, didox_loaded_at=loaded.isoformat())
    return s


def ids(data):
    return [i["id"] for i in data["items"]]


@pytest.mark.parametrize("code, flow, st, diffs, want", [
    ("matched", "in", "signed", (), None), ("matched", "out", "sended", (), "pending_out"), ("matched", "in", "received", (), "pending_in"),
    ("missing", "in", "signed", (), "missing_in"), ("missing", "in", "received", (), "pending_in"), ("missing", "out", "sended", (), "missing_out"),
    ("onec_only", "out", "onec_only", (), "onec_only_out"), ("deleted_in_1c", "out", "deleted", (), "deleted_in_1c"),
    ("deleted_replaced", "out", "deleted", (), None), ("skipped", "in", "rejected", (), None), ("partial", "in", "signed", (), "partial"),
    ("differences", "in", "signed", ("Faktura umumiy summasi farqli.", "Kontragent STIRi farqli yoki 1C da tasdiqlanmagan."), "counterparty"),
    ("differences", "in", "signed", ("MXIK farqli: x", "Faktura umumiy summasi farqli."), "amount"),
    ("differences", "in", "signed", ("Miqdor farqli: x",), "amount"),
    ("differences", "in", "signed", ("Faktura sanasi farqli: 2026-05-02", "MXIK farqli: x"), "requisites"),
    ("differences", "in", "signed", ("Tasdiqlangan EHF uchun 1C hujjati qoralama holatida.",), "document"),
    ("differences", "in", "signed", ("MXIK farqli: x",), "mxik")])
def test_every_problem_has_one_plain_reason(code, flow, st, diffs, want):
    r = row(1, code, flow, st, diffs)
    assert issue_of(r) == want
    assert want is None or want in {t[0] for t in services_today.EHF_TASKS}


def test_tasks_are_ordered_and_open_exact_rows():
    rows = [row(1, "matched", status="duplicate"), row(2, "missing", amount=250), row(3, "missing", amount=50),
            row(4, "partial"), row(5, "onec_only", "out", "onec_only"), row(6, "differences", diffs=["MXIK farqli: x"])]
    data = services_today.build(session_with(rows), NOW)
    assert ids(data) == ["missing_in", "bank_load", "onec_only_out", "mxik", "partial"]
    first = data["items"][0]
    assert first["title"].startswith("2 ta kirim faktura") and first["sum"] == 300 and first["ids"] == [rows[1]["id"], rows[2]["id"]]
    assert data["ok"]["ehf"] == 1


def test_outdated_result_is_not_shown_as_truth():
    s = session_with([row(2, "missing")])
    s.analyzed_with["didox_ver"] = "old"
    assert ids(services_today.build(s, NOW)) == ["ehf_refresh", "bank_load"]


def test_old_or_empty_data_asks_to_load():
    assert "ehf_old" in ids(services_today.build(session_with([row(1, "matched")], NOW - timedelta(days=2)), NOW))
    assert ids(services_today.build(session_with([]), NOW)) == ["ehf_load", "bank_load"]
    db.update_firm(DEMO_FIRM, {"edocs_enabled": False})
    assert ids(services_today.build(core.get_session("t2", DEMO_FIRM), NOW)) == ["bank_load"]  # EHF ulanmagan — so'ralmaydi


def test_bank_tasks_and_statement_age():
    s = core.get_session("t3", DEMO_FIRM)
    asyncio.run(core.load_sample(s))
    s.statement = Statement(rows=[BankRow(date=date(2026, 5, 1), number="1", direction="kirim", amount=1)])
    data = services_today.build(s, NOW)
    got = {i["id"]: i for i in data["items"]}
    assert got["bank_new"]["count"] == 9 and got["bank_diff"]["count"] == 1 and got["bank_blocked"]["count"] == 1
    assert got["bank_old"]["title"] == "Bank vipiskasi 01.05.2026 gacha" and data["ok"]["bank"] == 3
    s.statement.rows[0].date = date(2026, 5, 19)
    assert "bank_old" not in ids(services_today.build(s, NOW))


def test_api_reads_saved_result_without_1c(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("1C ga so'rov bo'lmasligi kerak")
    c, h = client("viewer")
    monkeypatch.setattr(core, "readable_onec", boom)
    monkeypatch.setattr(core, "onec_status", boom)
    r = c.get("/api/today", headers=h)
    assert r.status_code == 200 and r.json()["firm_id"] == DEMO_FIRM and r.json()["items"]
    c.cookies.clear()
    assert c.get("/api/today", headers=h).status_code == 401
