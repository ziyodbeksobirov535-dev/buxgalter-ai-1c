"""📗 Google Sheets sklad jadvali: faqat o'qish, service account JWT, xatolar va Notion o'rniga ishlashi (sun'iy ma'lumot)."""
import asyncio
import base64
import json
import os

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

import db
import main
import services_gsheets as gs
import services_notion as sn
from tests.conftest import DEMO_FIRM

SID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-xyz"
EMAIL = "buxgalter@test-project.iam.gserviceaccount.com"
PASSWORD = "sinov-12345"
VALUES = [[], ["Tovar", "Miqdor", "Birlik", "Kirim narxi NDSsiz", "Turi", "Izoh"],
          ["ВВГнг(А) 3х2,5", 120, "m", 1000, "Erkin", ""], [], ["Хомут 300", "3", "juft", "500", "", " eski "],
          ["Kabel zaxira", 50, "m", 900, "Zaxira"], ["Tugagan", 0, "m", 10]]


@pytest.fixture()
def key():
    pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = pk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption()).decode()
    data = {"type": "service_account", "client_email": EMAIL, "private_key": pem, "private_key_id": "k1",
            "token_uri": "https://oauth2.googleapis.com/token"}
    gs.key_file().write_text(json.dumps(data), encoding="utf-8")
    return pk.public_key()


def google(pub, values=VALUES, status=200, body="x", sheets=None):
    calls = []

    def handler(req):
        calls.append(req)
        if req.url.host == "oauth2.googleapis.com":
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            head, claims, sig = form["assertion"].split(".")
            pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
            pub.verify(pad(sig), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
            c = json.loads(pad(claims))
            assert c["iss"] == EMAIL and c["scope"].endswith("spreadsheets.readonly") and c["exp"] - c["iat"] == 3600
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        assert req.method == "GET" and req.headers["Authorization"] == "Bearer at"
        if status != 200:
            return httpx.Response(status, text=body)
        if "/values/" in req.url.path:
            assert req.url.params["valueRenderOption"] == "UNFORMATTED_VALUE"
            return httpx.Response(200, json={"values": values})
        return httpx.Response(200, json={"sheets": sheets or [{"properties": {"sheetId": 0, "title": "Sklad"}},
                                                               {"properties": {"sheetId": 77, "title": "Eski's"}}]})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), calls


def test_parse_ref_link_gid_and_errors():
    assert gs.parse_ref(f"https://docs.google.com/spreadsheets/d/{SID}/edit#gid=77") == (SID, 77)
    assert gs.parse_ref(f"https://docs.google.com/spreadsheets/d/{SID}/edit?usp=sharing") == (SID, None)
    assert gs.normalize_ref(SID) == SID and gs.normalize_ref(f"{SID}#gid=5") == f"{SID}#gid=5"
    with pytest.raises(gs.GSheetsError):
        gs.parse_ref("sklad")


def test_values_to_rows_header_and_links():
    rows = gs.values_to_rows(VALUES, "L")
    assert [r["Tovar"] for r in rows] == ["ВВГнг(А) 3х2,5", "Хомут 300", "Kabel zaxira", "Tugagan"]
    assert rows[1]["Izoh"] == "eski" and rows[2]["Izoh"] == "" and rows[1]["url"] == "L&range=A5"
    assert gs.values_to_rows([[], [""]], "L") == []


def test_live_read_via_service_account_and_build(key):
    c, calls = google(key)
    s = asyncio.run(sn.stock({"id": DEMO_FIRM, "gsheet_stock": SID, "notion_token": "tok", "notion_stock_db": "x"}, c))
    assert [(r.method, r.url.host) for r in calls] == [("POST", "oauth2.googleapis.com"),
                                                       ("GET", "sheets.googleapis.com"), ("GET", "sheets.googleapis.com")]
    assert "/values/%27Sklad%27" in calls[2].url.raw_path.decode()  # gid yo'q — birinchi varaq
    assert s["live"] and s["provider"] == "gsheets" and s["share_email"] == EMAIL and s["count"] == 3
    assert [g["title"] for g in s["groups"]] == ["Erkin", "Zaxira"]
    item = s["groups"][0]["items"][0]
    assert item["qty"] == 120.0 and item["sum"] == 120000.0 and item["url"].endswith("#gid=0&range=A3")
    assert sn.load_snapshot(DEMO_FIRM)["source"] == "gsheets"
    # token xotirada keshlanadi — ikkinchi o'qishda qayta POST yo'q
    c2, calls2 = google(key)
    asyncio.run(sn.stock({"id": DEMO_FIRM, "gsheet_stock": f"{SID}#gid=77"}, c2))
    assert [r.method for r in calls2] == ["GET", "GET"] and "%27Eski%27%27s%27" in calls2[1].url.raw_path.decode()


def test_errors_fall_back_to_snapshot_with_clear_warning(key):
    sn.save_snapshot(DEMO_FIRM, [{"Tovar": "A", "Miqdor": 5, "Birlik": "dona"}], "gsheets")
    firm = {"id": DEMO_FIRM, "gsheet_stock": SID}
    c, _ = google(key, status=403, body='{"error": {"status": "PERMISSION_DENIED"}}')
    s = asyncio.run(sn.stock(firm, c))
    assert not s["live"] and s["count"] == 1 and EMAIL in s["warning"] and "Viewer" in s["warning"]
    c, _ = google(key, status=403, body="SERVICE_DISABLED")
    assert "API yoqilmagan" in asyncio.run(sn.stock(firm, c))["warning"]
    c, _ = google(key, status=404)
    assert "topilmadi" in asyncio.run(sn.stock(firm, c))["warning"]
    c, _ = google(key, sheets=[{"properties": {"sheetId": 0, "title": "A"}}])
    assert "gid" in asyncio.run(sn.stock({"id": DEMO_FIRM, "gsheet_stock": f"{SID}#gid=9"}, c))["warning"]


def test_without_key_no_request_is_sent():
    calls = []
    c = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(500)))
    s = asyncio.run(sn.stock({"id": 999, "gsheet_stock": SID}, c))
    assert calls == [] and "kaliti topilmadi" in s["error"] and s["provider"] == "gsheets" and s["share_email"] == ""
    assert not os.path.exists(gs.key_file())


def test_firm_setting_link_normalized_and_api(key):
    f = db.update_firm(DEMO_FIRM, {"gsheet_stock": f"https://docs.google.com/spreadsheets/d/{SID}/edit#gid=77"})
    assert f["gsheet_stock"] == f"{SID}#gid=77" and db.firm_settings(DEMO_FIRM)["gsheet_stock"] == f"{SID}#gid=77"
    with pytest.raises(db.DBError, match="Google Sheets"):
        db.update_firm(DEMO_FIRM, {"gsheet_stock": "sklad"})
    db.create_user("u1", PASSWORD, "viewer", "U", firm_ids=[DEMO_FIRM])
    c = TestClient(main.app, base_url="http://127.0.0.1:8000")
    c.post("/api/auth/login", json={"username": "u1", "password": PASSWORD})
    h = {"X-Firm-Id": str(DEMO_FIRM)}
    assert c.get("/api/gsheets/info", headers=h).json() == {"key": True, "email": EMAIL}
    assert c.get("/api/stock", headers=h).json()["provider"] == "gsheets"
    assert TestClient(main.app, base_url="http://127.0.0.1:8000").get("/api/gsheets/info").status_code == 401
