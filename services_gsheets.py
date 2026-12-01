"""📗 Google Sheets'dagi sklad jadvali: faqat o'qish (Notion sklad bazasining o'rniga).

Ulanish — Google Cloud service account (bitta, barcha firmalar uchun): JSON kaliti
data/google-service-account.json (yoki GOOGLE_SERVICE_ACCOUNT_FILE). Ruxsat faqat
`spreadsheets.readonly`; jadval shu service account email'iga "Viewer" qilib ulashiladi.

Jadvalning birinchi to'ldirilgan qatori — sarlavha (Tovar, Miqdor, Birlik, Kirim narxi NDSsiz, ...).
Qatorlar Notion qatorlari bilan bir xil ko'rinishga keltiriladi, solishtirish services_notion da.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

import config

log = logging.getLogger("buxgalter.gsheets")

SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
TOKEN_URI = "https://oauth2.googleapis.com/token"
API = "https://sheets.googleapis.com/v4/spreadsheets"
TIMEOUT = 20.0
MAX_ROWS = 5000  # sklad uchun yetarli; undan ko'pi — noto'g'ri varaq bo'lishi mumkin
ID_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})")
_TOKENS: dict[str, tuple[str, float]] = {}  # client_email → (access token, tugash vaqti) — faqat xotirada


class GSheetsError(Exception):
    pass


def key_file() -> Path:
    return Path(os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or config.DATA_DIR / "google-service-account.json")


def load_key() -> dict | None:
    f = key_file()
    if not f.exists():
        return None
    try:
        key = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("Google service account kalitini o'qib bo'lmadi: %s", f)
        return None
    if key.get("type") != "service_account" or not key.get("client_email") or not key.get("private_key"):
        return None
    return key


def service_email() -> str:
    """Jadvalni ulashish kerak bo'lgan email (kalit bo'lmasa — bo'sh)."""
    return (load_key() or {}).get("client_email", "")


def parse_ref(value: str) -> tuple[str, int | None]:
    """Havola yoki ID → (jadval ID si, varaq gid'i yoki None). Saqlangan ko'rinish: "ID" yoki "ID#gid=N"."""
    value = (value or "").strip()
    m = ID_RE.search(value)
    sid = m.group(1) if m else value.split("#")[0].split("?")[0].strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", sid):
        raise GSheetsError("Google Sheets jadval havolasini kiriting (https://docs.google.com/spreadsheets/d/…)")
    g = re.search(r"[#&?]gid=(\d+)", value)
    return sid, (int(g.group(1)) if g else None)


def normalize_ref(value: str) -> str:
    sid, gid = parse_ref(value)
    return sid + (f"#gid={gid}" if gid is not None else "")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _assertion(key: dict, now: float) -> str:
    """Service account JWT (RS256) — Google OAuth token olish uchun."""
    head = {"alg": "RS256", "typ": "JWT", **({"kid": key["private_key_id"]} if key.get("private_key_id") else {})}
    claims = {"iss": key["client_email"], "scope": SCOPE, "aud": key.get("token_uri") or TOKEN_URI,
              "iat": int(now), "exp": int(now) + 3600}
    signing = _b64(json.dumps(head).encode()) + "." + _b64(json.dumps(claims).encode())
    pk = serialization.load_pem_private_key(key["private_key"].encode(), password=None)
    return signing + "." + _b64(pk.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256()))


async def _token(key: dict, client: httpx.AsyncClient) -> str:
    email = key["client_email"]
    cached = _TOKENS.get(email)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    try:
        assertion = _assertion(key, time.time())
    except (ValueError, TypeError) as e:
        raise GSheetsError("Google service account kaliti buzilgan (private_key o'qilmadi)") from e
    try:
        r = await client.post(key.get("token_uri") or TOKEN_URI,
                              data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    except httpx.HTTPError as e:
        raise GSheetsError(f"Google bilan aloqa yo'q: {e.__class__.__name__}") from e
    if r.status_code != 200:
        raise GSheetsError(f"Google kalitni qabul qilmadi ({r.status_code}): kalit o'chirilgan yoki noto'g'ri bo'lishi mumkin")
    data = r.json()
    _TOKENS[email] = (data["access_token"], time.time() + float(data.get("expires_in", 3600)))
    return data["access_token"]


def _check(r: httpx.Response, email: str) -> None:
    if r.status_code == 200:
        return
    text = r.text[:400]
    if r.status_code == 403 and ("SERVICE_DISABLED" in text or "has not been used" in text):
        raise GSheetsError("Google Cloud loyihasida Google Sheets API yoqilmagan (APIs & Services → Enable)")
    if r.status_code in (401, 403):
        _TOKENS.pop(email, None)
        raise GSheetsError(f"Jadvalga ruxsat yo'q: jadvalni {email} ga «Viewer» qilib ulashing (Share)")
    if r.status_code == 404:
        raise GSheetsError("Google Sheets jadvali topilmadi (404): havolani tekshiring")
    raise GSheetsError(f"Google Sheets xatosi ({r.status_code})")


def _cell(v):
    return v.strip() if isinstance(v, str) else v


def values_to_rows(values: list[list], link: str) -> list[dict]:
    """Varaq qiymatlari → Notion ko'rinishidagi qatorlar. Birinchi to'ldirilgan qator — sarlavha."""
    start = next((i for i, r in enumerate(values) if any(_cell(c) not in (None, "") for c in r)), None)
    if start is None:
        return []
    head = [str(_cell(c) or "").strip() for c in values[start]]
    rows = []
    for n, raw in enumerate(values[start + 1:], start=start + 2):  # n — varaqdagi qator raqami
        row = {h: _cell(raw[i]) if i < len(raw) else "" for i, h in enumerate(head) if h}
        if not any(v not in (None, "") for v in row.values()):
            continue
        row["url"] = f"{link}&range=A{n}"
        row["edited"] = ""
        rows.append(row)
    return rows


async def fetch_rows(ref: str, client: httpx.AsyncClient | None = None) -> list[dict]:
    """Jadvaldan qatorlar (faqat GET). ref — "ID" yoki "ID#gid=N"; gid bo'lmasa birinchi varaq."""
    key = load_key()
    if not key:
        raise GSheetsError(f"Google service account kaliti topilmadi: {key_file().name} ni data/ papkasiga qo'ying")
    sid, gid = parse_ref(ref)
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT)
    try:
        headers = {"Authorization": f"Bearer {await _token(key, client)}"}
        try:
            r = await client.get(f"{API}/{sid}", headers=headers,
                                 params={"fields": "sheets.properties(sheetId,title)"})
            _check(r, key["client_email"])
            sheets = [s["properties"] for s in r.json().get("sheets", [])]
            sheet = next((s for s in sheets if s.get("sheetId") == gid), None) if gid is not None else None
            if gid is not None and sheet is None:
                raise GSheetsError("Havoladagi varaq (gid) jadvalda topilmadi")
            sheet = sheet or (sheets[0] if sheets else None)
            if not sheet:
                return []
            title = "'" + sheet["title"].replace("'", "''") + "'"
            r = await client.get(f"{API}/{sid}/values/{quote(title, safe='')}", headers=headers,
                                 params={"valueRenderOption": "UNFORMATTED_VALUE", "majorDimension": "ROWS"})
            _check(r, key["client_email"])
        except httpx.HTTPError as e:
            raise GSheetsError(f"Google bilan aloqa yo'q: {e.__class__.__name__}") from e
        values = r.json().get("values", [])
        if len(values) > MAX_ROWS:
            raise GSheetsError(f"Varaqda {len(values)} qator — {MAX_ROWS} dan ko'p; sklad varag'ini havolada tanlang")
        link = f"https://docs.google.com/spreadsheets/d/{sid}/edit#gid={sheet.get('sheetId', 0)}"
        return values_to_rows(values, link)
    finally:
        if own:
            await client.aclose()
