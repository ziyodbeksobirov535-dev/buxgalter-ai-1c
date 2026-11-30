# Claude'ga 1C ni ulash (MCP server)

`mcp_server.py` — Claude Desktop / Claude Code uchun MCP server. Claude 1C dan **real vaqtda, faqat o'qib**
javob beradi: firma egasi dashboardidagi o'qish yo'li (tashkilot STIR/GUID tekshiruvi, faqat GET).
1C login/paroli Claude'ga berilmaydi — ular `data/app.db` da shifrlangan holda qoladi. `WRITES_ENABLED` o'zgarmaydi.

## Vositalar
| Vosita | Nima beradi |
|---|---|
| `firmalar_royxati` | Ruxsat etilgan firmalar (id, nomi, STIR) |
| `biznes_holati` | Bank/kassa, qarzlar jami, ombor, davr foyda-zarari |
| `qarzlar` | Kontragentlar bo'yicha qarz/avanslar, yoshi (hujjat yoki FIFO), ogohlantirishlar |
| `ombor` | Tovar qoldig'i: MXIK, miqdor, qiymat |
| `hujjatlar` | Davrdagi sotuv/xarid/bank/kassa/faktura hujjatlari (50 tadan) |
| `hujjat` | Bitta hujjatning tovar qatorlari va to'lov maqsadi |
| `tovar_kartochkasi` | Tovar oboroti: davr boshi/oxiri qoldig'i, har bir kirim/chiqim (hujjat, kontragent, miqdor, narx) |

## O'rnatish
```bash
.venv/bin/pip install -r requirements-mcp.txt
```

### Claude Desktop
`~/Library/Application Support/Claude/claude_desktop_config.json` faylidagi `mcpServers` ga qo'shing
(yo'llarni o'z kompyuteringizdagi loyiha papkasiga moslang):
```json
{
  "mcpServers": {
    "buxgalter-1c": {
      "command": "/ABSOLUT/YO'L/buxgalter-ai-1c/.venv/bin/python",
      "args": ["/ABSOLUT/YO'L/buxgalter-ai-1c/mcp_server.py"],
      "env": {"BUXGALTER_MCP_FIRMS": "2"}
    }
  }
}
```
Claude Desktop'ni to'liq yopib qayta oching. Chatda: «Firmamning bugungi qarzdorlari kim?», «1x150 kabelning
yil boshidan kartochkasini ko'rsat».

### Claude Code
```bash
claude mcp add buxgalter-1c --env BUXGALTER_MCP_FIRMS=2 -- /ABSOLUT/YO'L/buxgalter-ai-1c/.venv/bin/python /ABSOLUT/YO'L/buxgalter-ai-1c/mcp_server.py
```

## Eslatmalar
- `BUXGALTER_MCP_FIRMS` — vergul bilan firma ID lari; bo'sh bo'lsa barcha faol firmalar ochiladi.
- Server Mac'da Claude ishga tushirganda ishlaydi; 1C ga internet orqali ulanish kerak. Qoldiq/foyda 60 s keshlanadi
  (`yangilash: true` — keshsiz), kontragent/tovar nomlari 30 daqiqa.
- Server ishga tushganda va keyin har 5 daqiqada ma'lumotlarni fonda o'qiydi (birinchisi ~1,5 daqiqa); vositalar
  oxirgi natijani darhol beradi, vaqti `malumot_vaqti` da. Boshqa davr foydasi alohida (~1 s) hisoblanadi.
  Qidiruv kirill/lotin «х/x» va bo'shliqni farqlamaydi.
- Hech qanday yozish vositasi yo'q; qo'shilmasin (AGENTS.md qoidalari).
