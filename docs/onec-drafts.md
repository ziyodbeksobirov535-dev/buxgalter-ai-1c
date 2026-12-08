# E-DOCS fakturasidan 1C qoralamasi

E-DOCS'dagi kirim yoki chiqim fakturasi 1C da bo'lmasa, BUXGALTER AI uni 1C ga **o'tkazilmagan qoralama**
qilib kiritadi: `ПоступлениеТоваровУслуг` (kirim) yoki `РеализацияТоваровУслуг` (chiqim). Tekshirish va o'tkazishni
1C da o'zingiz qilasiz.

## Yoqish
1. Administrator: ⚙️ Sozlamalar → Ulanishlar → «E-DOCS fakturasidan 1C da kirim/chiqim qoralamasini yaratishga ruxsat».
2. 1C OData foydalanuvchisida shu ikki hujjatni **yozish** huquqi bo'lishi kerak. Huquq bo'lmasa 1C (yoki hosting
   proksi-serveri) 403 qaytaradi — hech narsa yaratilmaydi, dastur xabar beradi.

## Ishlatish
1. EHF sahifasida davrni yuklang (E-DOCS → 1C sverka).
2. Qidiruvga faktura raqamini yozing, «🟡 1C da topilmadi» qatorini oching.
3. «1C qoralamasini tayyorlash» — dastur 1C dan faqat o'qiydi va ko'rinishni beradi: kontragent, shartnoma, namuna
   hujjat, har tovarning 1C nomenklaturasi. MXIK bo'yicha bir nechta tovar bo'lsa — ro'yxatdan tanlang.
4. «1C da qoralama yaratish» → tasdiqlang. 1C hujjat raqami ko'rsatiladi.

## Nima qilinmaydi
- Kontragent, shartnoma, nomenklatura yaratilmaydi — 1C da bo'lmasa qoralama to'xtaydi.
- Hujjat o'tkazilmaydi (Post), o'zgartirilmaydi, o'chirilmaydi.
- Bitta fakturadan bitta qoralama. Javob noma'lum bo'lsa (aloqa uzildi) qayta yuborilmaydi — 1C da tekshiring.
- Yuborishdan oldin 1C qayta tekshiriladi: o'xshash hujjat (raqam/sana/summa/STIR) bo'lsa yaratilmaydi.
- AI agent, Telegram va MCP server qoralama yarata olmaydi.

## Qoralama qanday to'ldiriladi
- Sana — faktura sanasi; kirimda «Входящий номер/дата» — faktura raqami/sanasi.
- Sklad, valyuta, hisob-kitob schyotlari va boshqa sarlavha rekvizitlari — shu turdagi oxirgi o'tkazilgan
  hujjatdan (avval shu kontragentniki). Qator schyotlari — namuna hujjatdagi shu tovar qatoridan.
- Summalar QQS bilan (`СуммаВключаетНДС`), narx = summa / miqdor. Izohda «BUXGALTER AI: E-DOCS faktura № …».
