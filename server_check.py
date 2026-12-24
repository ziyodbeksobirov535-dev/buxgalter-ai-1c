"""🌐 Shu kompyuter yoki serverdan kerakli saytlar ochiladimi — PAROLSIZ tekshiruv.

Har saytning bosh manziliga bitta oddiy GET. Login, parol, STIR yuborilmaydi; bazaga qaralmaydi; qayta urinilmaydi.
Ishga tushirish:  python server_check.py            (hammasi)
                  python server_check.py 1c.uzcloud.uz   (faqat shu sayt)
"""
from __future__ import annotations

import re
import sys

import httpx

SITES = {
    "1c.uzcloud.uz": "1C (uzcloud)",
    "api.edocs.uz": "E-DOCS",
    "api.telegram.org": "Telegram",
    "generativelanguage.googleapis.com": "Gemini AI",
}


def check(host: str, client: httpx.Client) -> tuple[bool, str]:
    try:
        code = client.get(f"https://{host}/").status_code
    except httpx.TimeoutException:
        return False, "javob kelmadi (vaqt tugadi)"
    except httpx.HTTPError as e:
        return False, f"ulanib bo'lmadi ({type(e).__name__})"
    if code in (403, 451):
        return False, f"sayt bor, lekin kiritmadi ({code})"
    if code == 429:
        return True, "ochiladi, lekin hozir kutishni so'rayapti (429)"
    if code >= 500:
        return False, f"sayt xato qaytardi ({code})"
    return True, f"ochiladi ({code})"  # 401/404 ham bo'ladi: bosh sahifa yo'q, lekin server javob berdi


def main(args: list[str]) -> int:
    hosts = args or list(SITES)
    if not all(re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", h) for h in hosts):
        print("Faqat sayt nomini yozing, masalan: 1c.uzcloud.uz")
        return 2
    all_ok = True
    with httpx.Client(timeout=20, follow_redirects=False) as client:
        for host in hosts:
            ok, note = check(host, client)
            all_ok = all_ok and ok
            print(f"{'✅' if ok else '❌'} {SITES.get(host, host)}: {note}")
    print("\nHammasi ochildi." if all_ok else "\nBa'zi saytlar ochilmadi — ma'lumotni bu serverga ko'chirmang.")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
