# 📗 Google Sheets sklad jadvalini ulash

BUXGALTER AI skladni Notion o'rniga Google Sheets jadvalidan **faqat o'qiydi** va 1C qoldig'i bilan solishtiradi
(Sklad sahifasi → «📗 Google Sheets» / «⚖️ Solishtirish», AI chatdagi ombor savollari ham shu jadvaldan).
Dastur jadvalga hech narsa yozmaydi: Google ruxsati faqat `spreadsheets.readonly`.

## 1. Jadval ko'rinishi

Birinchi to'ldirilgan qator — sarlavha. Ustun nomlari (Notion bazasi bilan bir xil, tartibi muhim emas):

| Ustun | Majburiy | Izoh |
|---|---|---|
| `Tovar` (yoki `Nomi`, `Наименование`) | ha | tovar nomi |
| `Miqdor` (yoki `Qoldiq`, `Остаток`) | ha | son, masalan `120` yoki `1 200,5` |
| `Birlik` | yo'q | m, dona, kg, juft… |
| `Kirim narxi NDSsiz` | yo'q | ombor qiymati = miqdor × shu narx |
| `Sotuv narxi NDSsiz`, `Sotuv narxi NDS bilan` | yo'q | |
| `Turi` | yo'q | Erkin / Zaxira / … (guruhlash) |
| `Band kimga`, `Partiya/manba`, `Izoh` | yo'q | izohga `1C nomi: '…'` yozilsa, 1C dagi nomga aniq bog'lanadi |

Bo'sh qatorlar o'tkazib yuboriladi. Bir nechta varaq bo'lsa, kerakli varaqni ochib havolani nusxalang (`#gid=…` bilan).

## 2. Google service account (bir marta, ~10 daqiqa)

1. <https://console.cloud.google.com/> → yuqorida loyiha tanlash → **New project** (masalan `buxgalter-ai`) → Create.
2. **APIs & Services → Library** → «Google Sheets API» → **Enable**.
3. **APIs & Services → Credentials → Create credentials → Service account** → nomi `buxgalter-ai` → Done
   (rol berish shart emas).
4. Yaratilgan service account → **Keys → Add key → Create new key → JSON** → fayl yuklanadi.
5. Faylni `data/google-service-account.json` nomi bilan loyiha papkasidagi `data/` ga qo'ying
   (`data/` git'ga va Docker obraziga kirmaydi). Boshqa joy kerak bo'lsa: `.env` da `GOOGLE_SERVICE_ACCOUNT_FILE=/to'liq/yo'l.json`.
6. Serverni qayta ishga tushirish shart emas — kalit har o'qishda tekshiriladi.

## 3. Jadvalni ulashish va dasturga ulash

1. BUXGALTER AI → **Sozlamalar → Ulanishlar → 📗 Google Sheets sklad**: u yerda service account email'i ko'rinadi
   (`…@….iam.gserviceaccount.com`).
2. Google Sheets'da jadval → **Share** → shu email → **Viewer** → Send (bildirishnomani o'chirib qo'ysa bo'ladi).
3. Jadval havolasini (brauzer manzili) maydonga qo'ying → **💾 Saqlash**.
4. **Sklad → 📗 Google Sheets → 🔄 Google Sheets'dan yangilash.**

Havola kiritilgan firmada Google Sheets Notion'dan ustun. Notion'ga qaytish uchun havolani o'chirib saqlang.

## Xatolar

| Xabar | Sabab |
|---|---|
| «kaliti topilmadi» | `data/google-service-account.json` yo'q yoki JSON service account emas |
| «Jadvalga ruxsat yo'q: … ga Viewer qilib ulashing» | jadval service account'ga ulashilmagan |
| «Google Sheets API yoqilmagan» | 2-qadamdagi Enable qilinmagan |
| «jadvali topilmadi (404)» | havola noto'g'ri yoki jadval o'chirilgan |
| «Google kalitni qabul qilmadi» | kalit o'chirilgan — yangi JSON kalit yarating |

Jonli o'qib bo'lmasa, oxirgi muvaffaqiyatli o'qilgan nusxa (sanasi bilan) ko'rsatiladi.

## Texnik

- `services_gsheets.py`: service account JWT (RS256, `cryptography`) → `oauth2.googleapis.com/token` (bitta POST, token
  faqat xotirada ~1 soat), keyin faqat GET: varaqlar ro'yxati va `values` (`UNFORMATTED_VALUE`). 5000 qatordan ko'p varaq rad etiladi.
- Qatorlar Notion qatorlari ko'rinishiga keltiriladi; nusxa `data/notion_stock/<firma>.json` (manba `gsheets`).
- Firma sozlamasi `gsheet_stock` — `ID` yoki `ID#gid=N`. Testlar: `tests/test_gsheets.py` (sun'iy kalit va jadval).
