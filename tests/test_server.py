"""Internetdagi server (Fly.io) sozlamasi: manzil, mijoz IP si, ochiq API ro'yxati, parolsiz tekshiruv."""
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import config
import db
import main
import server_check

ROOT = Path(__file__).resolve().parent.parent


def _config(**env) -> dict:
    """config.py ni toza muhitda yuklash (moduldagi qiymatlar import paytida hisoblanadi)."""
    code = ("import json, config, main; print(json.dumps([config.WEBAPP_URL, config.ALLOWED_HOSTS, "
            "config.CLIENT_IP_HEADER, main.app.openapi_url, main.app.docs_url]))")
    base = {k: v for k, v in os.environ.items() if k not in ("FLY_APP_NAME", "WEBAPP_URL", "ALLOWED_HOSTS")}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**base, "WEBAPP_URL": "", **env},
                         capture_output=True, text=True, check=True).stdout
    return dict(zip(("url", "hosts", "ip", "openapi", "docs"), json.loads(out.splitlines()[-1])))


def test_fly_address_is_detected_and_api_list_hidden():
    c = _config(FLY_APP_NAME="sinov-bux")
    assert c["url"] == "https://sinov-bux.fly.dev" and "sinov-bux.fly.dev" in c["hosts"]
    assert c["ip"] == "fly-client-ip" and c["openapi"] is None and c["docs"] is None


def test_local_run_is_unchanged():
    c = _config()
    assert c["url"] == "" and c["ip"] == "" and c["docs"] == "/docs"


def _fail(client, i, **headers):
    return client.post("/api/auth/login", json={"username": f"yoq{i}", "password": "xato-parol"}, headers=headers).status_code


def test_login_lock_cannot_be_bypassed_with_fake_ip(monkeypatch):
    monkeypatch.setattr(config, "CLIENT_IP_HEADER", "fly-client-ip")
    with TestClient(main.app, base_url="http://127.0.0.1") as client:
        codes = [_fail(client, i, **{"fly-client-ip": "203.0.113.7", "cf-connecting-ip": f"198.51.100.{i}",
                                     "x-forwarded-for": f"198.51.100.{i}"}) for i in range(db.LOGIN_MAX_FAILS_IP + 1)]
        assert codes[-1] == 429 and codes[0] == 401
        assert _fail(client, 99, **{"fly-client-ip": "203.0.113.8"}) == 401  # boshqa odam bloklanmaydi


def test_first_account_cannot_be_created_from_internet():
    with TestClient(main.app, base_url="http://127.0.0.1") as client:
        r = client.post("/api/auth/setup", json={"username": "begona", "password": "Uzun-parol-1"},
                        headers={"x-forwarded-for": "203.0.113.7"})
    assert r.status_code == 403 and db.user_count() == 0


def test_fly_file_keeps_one_always_on_machine_with_disk():
    c = tomllib.loads((ROOT / "fly.toml").read_text("utf-8"))
    assert c["http_service"]["auto_stop_machines"] == "off" and c["http_service"]["force_https"] is True
    assert c["mounts"]["destination"] == "/app/data" and len(c["vm"]) == 1
    assert c["env"]["TZ"] == "Asia/Tashkent" and str(c["http_service"]["internal_port"]) == c["env"]["PORT"]
    assert "app" not in c  # ilova nomi ochiq repozitoriyga yozilmaydi


def test_private_files_stay_out_of_image():
    ignored = (ROOT / ".dockerignore").read_text("utf-8").split()
    assert {"data/", ".env", ".env.*", ".git"} <= set(ignored)


@pytest.mark.parametrize("status,ok", [(200, True), (302, True), (404, True), (429, True), (403, False), (502, False)])
def test_check_reads_answers_without_credentials(status, ok):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(status)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert server_check.check("1c.uzcloud.uz", c)[0] is ok
    assert len(seen) == 1 and seen[0].method == "GET" and str(seen[0].url) == "https://1c.uzcloud.uz/"
    assert "authorization" not in seen[0].headers and not seen[0].content


def test_check_reports_no_connection_and_rejects_paths():
    def boom(_req):
        raise httpx.ConnectError("yo'q")

    with httpx.Client(transport=httpx.MockTransport(boom)) as c:
        assert server_check.check("api.edocs.uz", c)[0] is False
    assert server_check.main(["https://1c.uzcloud.uz/a/bpuz"]) == 2


@pytest.mark.parametrize("password", ["qisqa-1", "1234567890", "parol12345", "Password!2026", "aaaaaaaaaaab", "zokirov-2026"])
def test_easy_passwords_are_refused(password):
    with pytest.raises(db.DBError):
        db.create_user("zokirov", password, "owner")
    user = db.create_user("zokirov", "Yomgir-kitob-41", "owner")
    with pytest.raises(db.DBError):
        db.update_user(user["id"], password=password)
    assert db.authenticate("zokirov", "Yomgir-kitob-41") and not db.authenticate("zokirov", "yomgir-kitob-41")


def test_pages_cannot_be_framed_by_other_sites():
    with TestClient(main.app, base_url="http://127.0.0.1") as client:
        r = client.get("/login")
        assert "frame-ancestors 'self'" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff" and "strict-transport-security" not in r.headers
        assert "strict-transport-security" in client.get("/login", headers={"x-forwarded-proto": "https"}).headers
