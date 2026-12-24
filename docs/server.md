# Dasturni internet serveriga qo'yish (Fly.io)

Holat: sozlama fayllari tayyor, **hali hech qaysi serverga qo'yilmagan**. Sozlama: `fly.toml`, `Dockerfile`.

## Narxi (Fly.io sahifalari, 2026-12-24)
- Kartasiz: bir martalik $1 kredit, 7 kun. Server har 5 daqiqada o'chadi — faqat sinov uchun yaraydi.
- Karta bilan: har oy $5 lik limit. Bizga taxminan $4,4 ketadi (Frankfurt, 512 MB, 1 GB disk) — zaxira kam.
- ⚠️ **$5 dan oshsa, faqat ortiqchasi emas, butun oyning puli yechiladi.** Shuning uchun bitta server, xotira va diskni
  oshirmang; hisobni Fly.io sahifasida oyda bir-ikki marta ko'ring.

## 1-bosqich — bo'sh sinov (kartasiz, ma'lumotsiz)
Maqsad: 1C, E-DOCS va Telegram o'sha serverdan ochiladimi. Parol va firma ma'lumoti yuborilmaydi.
`NOM` — o'zingiz tanlagan nom (lotin harf, raqam, chiziqcha), sayt manzili `https://NOM.fly.dev` bo'ladi.

```bash
brew install flyctl
```
```bash
fly auth signup
```
```bash
fly apps create NOM
```
```bash
fly deploy -a NOM --ha=false
```
```bash
fly ssh console -a NOM -C "python server_check.py"
```

`--ha=false` shart: usiz ikkita server ochiladi, baza va bot esa faqat bitta nusxada ishlaydi.
Biror qator ❌ bo'lsa to'xtang — ma'lumot ko'chirilmaydi, O'zbekistondagi server (Ahost, uzcloud) ko'riladi.
Bo'sh serverda begona odam akkaunt ocholmaydi: birinchi akkaunt faqat serverning ichidan yaratiladi.

## 2-bosqich — haqiqiy ishga o'tish (egasi alohida rozi bo'lgach)
1. Firma rahbari roziligi: 1C/E-DOCS parollari va firma ma'lumoti chet eldagi serverda turadi.
2. Fly.io'ga karta va ikki bosqichli kirish (2FA) — egasi o'zi. Dastur parollari uzun va boshqa joyda ishlatilmagan bo'lsin.
3. Mac'dagi dasturni to'xtatish (`stop.command`), keyin `data/` ni ko'chirish. Ikkalasi bir vaqtda ishlamasin:
   E-DOCS so'rovlari ikki barobar bo'ladi, bitta bot ikki joyda ishlamaydi. Claude MCP serveri ham 1C ni o'qiydi.
4. Bot kaliti — `fly secrets import` orqali (yashirin), `fly.toml` ga yozilmaydi.
5. Mac'dagi `data/` nusxasi o'chirilmaydi — bu zaxira. Fly.io diskni har kuni nusxalaydi, 5 kun saqlaydi.

1C ga yozish qulfi serverda ham o'zgarmaydi.

## Himoya
- Parol bazada ochiq turmaydi (scrypt xeshi); 1C/E-DOCS parollari shifrlangan.
- 5 marta xato — login 15 daqiqaga yopiladi; bitta IP dan 20 marta. IP faqat Fly.io yozgan sarlavhadan olinadi.
- 8 soat ishlatilmasa yoki 7 kundan keyin qayta kirish so'raladi. Faqat HTTPS.
- Yangi parol kamida 10 belgi; oson parollar rad etiladi (eski akkauntlarga ta'sir qilmaydi).
- Yo'q narsa: kirishda ikkinchi tasdiq (masalan Telegram kodi). Parol o'g'irlansa, himoya qolmaydi.
