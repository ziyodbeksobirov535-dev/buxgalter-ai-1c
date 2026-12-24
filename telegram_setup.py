"""📱 Telegram bot kalitini .env ga yozish (telegram.command shu faylni ishga tushiradi).

Kalit ekranda ko'rinmaydi, faqat api.telegram.org da tekshiriladi va faqat shu kompyuterdagi .env da saqlanadi.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ENV = Path(__file__).resolve().parent / ".env"
TOKEN_RE = re.compile(r"\d{5,}:[A-Za-z0-9_-]{30,}")


def bot_name(token: str) -> str:
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getMe", timeout=15) as r:
        return json.load(r)["result"]["username"]


def write_token(token: str, env: Path = ENV) -> None:
    """Boshqa qatorlarga tegmaydi."""
    lines = env.read_text("utf-8").splitlines() if env.exists() else []
    lines = [x for x in lines if not x.strip().startswith("TELEGRAM_BOT_TOKEN=")] + [f"TELEGRAM_BOT_TOKEN={token}"]
    tmp = env.with_name(".env.tmp")
    tmp.touch(mode=0o600)
    os.chmod(tmp, 0o600)
    tmp.write_text("\n".join(lines) + "\n", "utf-8")
    tmp.replace(env)


def main() -> int:
    print("📱 Telegram botni ulash\n\n1. Telegram'da @BotFather ni oching\n2. /newbot deb yozing va botga nom bering\n"
          "3. BotFather bergan kalitni nusxalab, shu yerga qo'ying va Enter bosing\n   (yozganingiz ekranda ko'rinmaydi — bu normal)\n")
    token = getpass.getpass("Kalit: ").strip()
    if not TOKEN_RE.fullmatch(token):
        print("❌ Bu kalitga o'xshamaydi. BotFather xabaridan to'liq nusxalab, qayta urining.")
        return 1
    try:
        name = bot_name(token)
    except urllib.error.HTTPError:
        print("❌ Telegram bu kalitni tanimadi. Qayta nusxalab ko'ring.")
        return 1
    except (OSError, ValueError, KeyError):
        print("❌ Telegram'ga ulanib bo'lmadi. Internetni tekshirib, qayta urining.")
        return 1
    write_token(token)
    print(f"✅ Bot ulandi: https://t.me/{name}\n\nEndi: dasturda Sozlamalar → Akkaunt va Telegram → «Kod olish» → «Telegram'da ochish».")
    return 0


if __name__ == "__main__":
    sys.exit(main())
