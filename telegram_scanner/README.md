# Telegram Scanner

Guruhlardagi xabarlarni berilgan iboralar bo'yicha kuzatib, mos kelgan
mijozlarni **o'sha guruh egasiga** yuboradigan tizim: **boshqaruv boti**
(aiogram) + **har bir foydalanuvchining shaxsiy sessiyasi** (Telethon).

> ⚠️ Markaziy "userbot" rejimi **yo'q**. Har bir foydalanuvchi o'z Telegram
> akkaunti bilan ulanadi, faqat o'zi qo'shgan guruhlar kuzatiladi va
> topilgan xabar faqat shu foydalanuvchiga boradi. **Kalit so'zlar bitta
> umumiy ro'yxat** — ularni faqat admin kiritadi (stop-so'zlar va mijoz
> so'zlari kabi alohida ro'yxatlar yo'q).

Bildirishnomalar faqat foydalanuvchining bot bilan shaxsiy chatiga yuboriladi;
Telegram Saved Messages'ga nusxa yuborilmaydi. Eski `SCANNER_SAVED_MESSAGES`
sozlamasi endi ishlatilmaydi. Bot bloklangan bo'lsa yoki Telegram API xatoligi
yuz bersa, bildirishnoma yetmasligi mumkin. Oddiy bildirishnomada xabar matni va mavjud yuboruvchi ma'lumotlari bor;
bu forward emas. Asl xabar o'chirilsa, uning havolasi ishlamasligi mumkin.
Himoyalangan xabar matni ko'chirilmaydi. Username bo'lmagan profil havolasi
Telegram cheklovlari sababli ishlamasligi mumkin.
Username yetishmasa, mos xabar uchun egasining sessiyasi orqali profilni
qisqa muddat yangilashga uriniladi (har egaga kamida 3 soniya oraliq,
0.8 soniya kutish va FloodWait pauzasi). Ko'rinadigan profil telefoni faqat
shu egaga yuboriladi; boshqa akkauntning kontakt telefoni ulashilmaydi.
Profil Telegram'da yashirilgan yoki olinmagan bo'lsa, uni ko'rsatib bo'lmaydi.

## O'rnatish

```bash
cd telegram_scanner
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # ichini o'z ma'lumotlaringiz bilan to'ldiring
```

`.env` uchun kerak bo'ladi:
- `API_ID` / `API_HASH` — https://my.telegram.org → API development tools
- `BOT_TOKEN` — @BotFather dan
- `ADMIN_ID` — @userinfobot dan olingan shaxsiy ID

## Ishga tushirish

```bash
.venv/bin/python main.py
```

`main.py` ikkalasini birga ko'taradi: boshqaruv boti va barcha
foydalanuvchilar sessiyalari. Alohida terminal kerak emas — foydalanuvchilar
akkauntlarini 📱 Akkaunt holati → 🔑 Akkauntni ulash orqali ulaydi.

## Replitda ishga tushirish

1. Replitda **Import from GitHub** qiling (yoki shu papkadagi fayllarni yuklang).
2. Chap menyudagi **Secrets (🔒)** bo'limiga quyidagilarni qo'shing —
   kalitlarni kodga yozmang:

   | Secret nomi | Qiymati |
   |---|---|
   | `API_ID` | my.telegram.org dan (faqat raqam) |
   | `API_HASH` | my.telegram.org dan |
   | `BOT_TOKEN` | @BotFather dan |
   | `ADMIN_ID` | @userinfobot dan (faqat raqam) |

3. **Run** tugmasini bosing (`.replit` sozlangan) yoki:

   ```bash
   python main.py
   ```

   ⚠️ `SESSION_ENCRYPTION_KEY` ni keyinchalik o'zgartirmang — aks holda
   saqlangan sessiyalar ochilmay qoladi.

Eslatma: Replit bepul tarifida loyiha "uxlab" qolishi mumkin — bot
to'xtab qolmasligi uchun Always On / Reserved VM kerak bo'lishi mumkin.

## Rollar: Admin va foydalanuvchilar (biznes, server modeli)

- **Admin** (`ADMIN_ID`, bitta odam): kalitlar (faqat admin kiritadi),
  xabar sharti (standart), tizim stop/start, 🧪 test, 📊 umumiy
  statistika, 👥 foydalanuvchilar, 📝 arizalar, 📣 xabar yuborish.
  Admin ham **o'z akkaunti bilan skanerlaydi**: 📱 Akkaunt holati orqali akkauntini
  ulaydi (tasdiqlash talab qilinmaydi), ➕ Guruh qo'shish bilan o'z
  guruhlarini qo'shadi va 📋 Guruhlarim da ko'radi. Admin guruhlari
  `user_groups` jadvalida o'z `owner_user_id` si bilan turadi, shuning
  uchun boshqa foydalanuvchilarnikidan aralashmaydi. Admin tarif talab
  qilmaydi — bu xatolarni o'z ko'zi bilan kuzatish uchun.
  Har bir foydalanuvchining guruhlari, xabar sharti, skaner holati,
  tarifi, sessiyasi va statistikasi **bitta foydalanuvchi
  kartochkasida** ko'rsatiladi. 👥 Foydalanuvchilar bo'limida avval
  ism-familiya tugmalari chiqadi — bosilsa kartochka ochiladi,
  kartochkada **⬅️ Orqaga** tugmasi bilan ro'yxatga qaytiladi.
  Kartochkadagi tartibli tugmalar: ⏰ Muddat berish, ⛔ Bloklash,
  🔄 Kartochkani yangilash, 🔌 Sessiyani uzish,
  🗑 Foydalanuvchini o'chirish.
- **Registratsiya (QR siz)**: ism-familiya (bitta xabar) → telefon
  `+998...` → kod DARHOL so'raladi va faqat botdagi **raqamli
  tugmalar** bilan teriladi (matn kod o'chiriladi) → 2FA (bo'lsa) →
  Telegram UID == bot UID tekshiruvi → sessiya Fernet bilan
  shifrlangan `pending` holatda → admin ✅/❌ tasdig'i. Tasdiqda
  sessiya qayta tekshirilib aktiv bo'ladi.
- **Har kimniki alohida**: har foydalanuvchi o'z sessiyasi bilan
  ishlaydi, o'z guruhlarini qo'shadi (maks. **200 ta**), o'chiradi,
  menyuda bitta UMUMIY ⏸Stop/▶️Start tugmasi bor. Xabar FAQAT o'sha
  guruh egasiga boradi.
- **Admin menyusi** (6 qator): 🔑 Kalit so'zlar · 🔔 Xabar sharti ·
  ➕ Guruh qo'shish · 🔎 Akkauntdagi guruhlar · 📋 Guruhlarim ·
  🧪 Skaner testi · 👥 Foydalanuvchilar · 📝 Arizalar ·
  📣 Xabar yuborish · 📊 Statistika · 📱 Akkaunt holati ·
  ⏸/▶️ Tizim (hammaga). Alohida 🔑 Login va ℹ️ Yordam tugmalari
  YO'Q — login kerak bo'lsa 📱 Akkaunt holati ichidan ochiladi.
- **Foydalanuvchi menyusi**: 🔴/🟢 Stop (bitta umumiy tugma, eng
  tepada), ➕ Guruh qo'shish, 📋 Guruhlarim, 📊 Statistika (faqat
  o'ziniki), 📱 Akkaunt holati (sessiya + tarif shu yerda),
  🧪 Skaner testi, 🔔 Xabar sharti, ℹ️ Yordam. Kalitlar va boshqa
  foydalanuvchilar ko'rinmaydi.
- **Tarif**: to'lov tizimi yo'q — og'zaki. Admin muddatni qo'lda
  yozadi (yoki 1/7/30/90 tugma); **yangi muddat eskisini bekor
  qiladi** (ustiga qo'shilmaydi). Tugashga 3/2/1 kun qolganda
  kuniga 1 marta ogohlantirish boradi. Muddati tugashi saqlangan sessiyani
  yoki skanerni o'zi to'xtatmaydi: qolgan Start, sessiya, tizim, guruh va
  filtr shartlari bajarilsa, mos xabar uchun faqat umumiy bildirishnoma
  yuborishga uriniladi; mijoz tafsilotlari yashiriladi. Bot API yetkazishi
  alohida va kafolatlanmaydi.
- Sessiyalar `SESSION_ENCRYPTION_KEY` bilan shifrlanadi (serverda
  alohida maxfiy kalit qo'ying).
- **Filtr zanjiri** (`filters.py`), 5 bosqich. Production skaner va
  namuna testi bir xil `evaluate()` zanjirini `allow_inactive_subscription=True`
  bilan ishlatadi; test esa aniq xabar guruhini tekshirmaydi (`check_group=False`):
  1. Tizim (admin) to'xtatmaganmi;
  2. Hisob bloklanmaganmi; tarif faolligi bildirishnoma tafsilotlariga ta'sir qiladi
     (admin uchun tarif talab qilinmaydi);
  3. Foydalanuvchining umumiy Stop/Start holati;
  4. Production xabari shu foydalanuvchining faol guruhidanmi (testda kamida
     bitta faol guruh borligi tekshiriladi);
  5. Kalit so'zlar yoki ball shartga yetadimi.
  Muddati tugagan tarif 2-bosqichda skanerni to'xtatmaydi; keyin qolgan
  bosqichlar o'tsa, bildirishnoma faqat umumiy bo'ladi. Test matn filtrini
  ko'rsatadi, lekin haqiqiy guruh a'zoligi yoki Bot API yetkazilishini
  kafolatlamaydi. Emoji va stikerlar sababli alohida blok yoki ball jarimasi yo'q.
- **Admin kalitlar tekshiruvi:** bot bilan shaxsiy chatda 🔑 Kalit so'zlar → 🔍 Kalit so'zlar tekshiruvi. Har bir mavjud kalitning o'zi namuna sifatida joriy filtr va admin chegarasi bilan tekshiriladi; barcha natijalar `.txt` faylda yuboriladi. Musbat namuna bilan manfiy kalit birga topilsa, ko'rib chiqish uchun belgilanadi. Bu barcha xabarlar yoki yozilish variantlarini qamrab olmaydi, guruh/sessiya/yetkazishni tekshirmaydi va hech bir kalit yoki vaznni o'zgartirmaydi.
- **Yangi kalit tekshiruvi:** ball rejimida ➕ So'z qo'shish orqali kiritilganda mavjud va yangi musbat kalitlar namuna qilib sinab ko'riladi. Yangi/o'zgargan kalit bilan bog'liq manfiy moslik topilsa, shaxsiy chatda hisobot va saqlash/bekor qilish tanlovi chiqadi. Ro'yxat yoki chegara tasdiqlashgacha o'zgarsa, qayta tekshirish kerak. Bu cheklangan namunalar bo'lib, barcha xabarlar tekshirilmaydi; import va mavjud kalit vaznini boshqa menyuda o'zgartirishga avtomatik tatbiq qilinmaydi.
- **Bitta umumiy ro'yxat**: faqat 🔑 Kalit so'zlar bor (admin
  kiritadi). Ro'yxatga yozuv: takror so'z (katta/kichik harf,
  lotin/kirill, tinish belgisi farqi bilan) qo'shilmaydi; xato
  shakl («mang'ud» → «mang'it»), 3 harfdan qisqa so'z va
  qo'shimchali shakl («toshkentga» — o'zak «toshkent» bor) rad
  etiladi. Ro'yxatga har doim lotin shakli yoziladi.
- **Vazn (ball) — ixtiyoriy, lekin tavsiya etiladi**: har bir kalit
  so'zning **vazni** bor. Musbat vazn — *mijoz belgisi* (`kerak` +3),
  manfiy vazn — *haydovchi belgisi* (`joy bor` −4). Ikki rejim bor:
  **🔢 hisob** (nechta kalit topildi — standart) va **⚖️ ball**
  (vaznlar yig'indisi ≥ chegara). Rejim va chegara 🔑 Kalit so'zlar
  sahifasidagi `⚖️ Rejim` / `🎯 Chegara` tugmalaridan boshqariladi.
- **Vaznni kiritishda yozish**: so'z oldiga `+3` yoki `-4` qo'yiladi.
  Musbat vaznda bir necha so'z — har biri alohida yozuv; manfiy vaznda
  bir necha so'z — **ibora** (`-4 joy bor`). Ibora musbatda ham kerak
  bo'lsa: `+2: kim bor` yoki `+2 "kim bor"`.
- **Vaznni keyin o'zgartirish**: 📋 To'liq ro'yxat da so'zni bosing —
  kartochka ochiladi: ➖0.5/➕0.5, tayyor qiymatlar (Mijoz 3/2/1,
  Neytral 0, Haydovchi −1/−3/−4), 🔒 qat'iylik va 🗑 o'chirish.
  Ro'yxatda har so'z oldida vazni ko'rinadi (`➕3 kerak`, `➖4 joy bor`).
- **Per-user chegara**: ball rejimida har foydalanuvchi o'z chegarasini
  tanlaydi (🔔 Xabar sharti → tugmalar 0.5…4.0, joriy qiymat ✅ bilan).
  Tanlamagan bo'lsa adminning umumiy chegarasi ishlatiladi; o'zi tanlagan
  bo'lsa 「↩️ Admin standartiga qaytish」 tugmasi chiqadi. Bu faqat
  o'ziga ta'sir qiladi — boshqa foydalanuvchilarga va adminga emas.
  Hisob rejimida esa eski oqim (nechta kalit) saqlanadi.
- **Fikr-mulohaza (o'z-o'zini sozlash)**: har bir bildirishnomada
  `✅ Foydali` / `❌ Keraksiz` tugmalari bor. Bosilganda o'sha xabarda
  qatnashgan so'zlarning vazni **avtomatik** moslashadi:
  ✅ — musbat so'zlar `+0.25`, manfiy so'zlar `0` tomon `+0.25`
  (ya'ni zaiflashadi); ❌ — faqat musbat so'zlar `−0.25`
  (manfiyga tegilmaydi — u o'z ishini qildi). Vazn hech qachon `0`
  bo'lib qolmaydi (belgi saqlanadi), chegarasi `±10`. Bir xabar faqat
  **bir marta** baholanadi. Ruxsat: bildirishnoma egasi yoki admin.
  📊 Statistikada `👍 Fikr-mulohaza` qatori ko'rinadi.
- **Nega manfiy yozuv qat'iy qidiriladi**: manfiy yozuv faqat aniq
  so'z yoki o'zak bo'yicha topiladi (imlo xatosi/prefiks yaqinligi
  ishlatilmaydi). Aks holda `xizmat` manfiysi «menga yuk tashish
  **xizmati** kerak» (mijoz) xabarini ham o'chirardi. Shu sababli
  manfiy ro'yxatga **umumiy so'z emas, haydovchi shakli** yoziladi:
  `xizmat ko'rsatamiz`, `qo'ng'iroq qiling`, `har kuni`, `reys`.
- **Ko'p so'zni bir martada kiritish**: bitta xabarda bir nechta
  so'z yuboriladi — probil, vergul yoki yangi qator bilan
  ajratiladi; har biri alohida kalit bo'ladi. Ro'yxat 20 tadan
  sahifalanadi (◀️ ▶️), so'z tugmasi bosilganda o'sha xabarning
  o'zi yangilanadi — ro'yxat yopilib qolmaydi.
- **Yozilish shakllari**: so'zlarni faqat **lotin** alifbosida kiritish
  yetarli. Skaner kirill alifbosini ham, "dangasa" yozilgan kirillni
  ham (ў→у, қ→к, ғ→г, ҳ→х) tanidi: `qarshi` = `қарши` = `карши`,
  `jo'naymiz` = `жўнаймиз` =
  `жунаймиз`. Yangi lotin harflari ham eski kalitlarga tenglashtiriladi:
  `ö` = `o'`, `ğ` = `g'`, `ş` = `sh`, `ç` = `ch`.
  Apostrof muhim: `bo'sh` to'g'ri, `bosh` — boshqa so'z.
  Fe'l shakllari ham mos keladi: `olamiz`/`olaman` (bir shaxs),
  `odam`/`odamlar`.
- **Tezlik**: kalitlar prefiks indeksi bo'yicha qidiriladi. 5000 ta
  kalitda bitta xabar ~2 ms (avval ~600 ms edi).

## Ish tartibi

1. **➕ Guruh qo'shish** tugmasi orqali guruh manzili (`@username`,
   t.me havola) yoki raqamli ID (`-100...`) dan birini yuboring.
   Skaner faqat shu yerda qo'shilgan guruhlarni tekshiradi —
   akkauntdagi barcha guruhlar avtomatik tortib kelinmaydi.
   Akkauntingiz shu guruhda a'zo bo'lishi shart: 30 soniya ichida
   tekshirilib, "✅ Guruh ulandi" yoki sababi bilan xato xabari keladi.
   Xato bo'lsa 🔄 Qayta tekshirish tugmasi bor. Ulangan akkaunt guruhdan
   chiqsa yoki chiqarilsa, a'zolik tekshiruvi buni tasdiqlagach (odatda
   10 daqiqagacha, Telegram yangilanishi kelsa tezroq) guruh kuzatuv
   ro'yxatidan o'chadi va limitdagi joy bo'shaydi; qayta a'zo bo'lganda
   guruhni kuzatuvga qayta qo'shing.
2. **📋 Guruhlarim** guruhlarni bitta sahifali xabarda (har sahifada 8 ta)
   ko'rsatadi. Ochishda ulangan akkaunt dialoglaridan joriy ochiq @username
   olinadi; ID orqali qo'shilgan ochiq guruhlar ham manzil bilan chiqadi.
   Har bir qator va o'chirish tugmasida guruh nomi ko'rsatiladi. Nomi hali
   aniqlanmagan bo'lsa ro'yxat ID si bilan ajratiladi. Ochiq manzili bo'lmagan
   yoki dialogda topilmagan guruhlar havolasiz ko'rsatiladi; dialoglar olinmasa,
   saqlangan manzillar tekshirilmagan deb belgilanadi. Maxfiy taklif havolalari
   chiqarilmaydi. 🗑 tugmasini bosganda
   tasdiq va holat ko'rinadi; u yerdan zarur bo'lsa qayta tekshirish mumkin.
   Stop/Start guruhga alohida EMAS — foydalanuvchi menyusining
   ENG TEPASIDA bitta UMUMIY tugma: yoniq bo'lsa `🔴 ⏸ Stop`,
   o'chiq bo'lsa `🟢 ▶️ Start` chiqadi va barcha guruhlariga
   bir vaqtda ta'sir qiladi. 📱 Akkaunt holati bo'limida tugmalar
   yo'q — faqat holat ko'rsatiladi (sessiyani uzish tugmasi yo'q).
   Menyuda shuningdek bitta umumiy **🧪 Skaner testi** tugmasi bor.
3. **➕ Kalit so'z qo'shish** orqali kalitlar qo'shing. Har bir so'z —
   alohida kalit, kalitlar soni **cheklanmagan**. Bitta xabarda bir
   nechta so'z yuborsangiz, har biri alohida kalit bo'lib saqlanadi.
4. **🔔 Xabar sharti**: kalitlardan kamida nechtasi topilsa xabar
   berilishi. Admin umumiy (standart) sonni belgilaydi; har bir
   foydalanuvchi menyudagi **🔔 Xabar sharti** dan O'Z shartini
   alohida belgilashi mumkin — bu faqat o'ziga ta'sir qiladi.
   Kalit so'zlarning o'zi esa umumiy (faqat admin kiritadi).
5. **🧪 Skaner testi** tugmasi diagnostika uchun: tizim, sessiya va
   guruhlar holatini ko'rsatadi va namuna xabarni tekshirib beradi.
   Bildirishnoma esa faqat o'sha guruh **egasiga** keladi — boshqa
   foydalanuvchilarga hech qachon yuborilmaydi.
   Replit logida `[SCAN]` yozuvlari qaysi bosqichda to'xtaganini,
   `[NOTIFY]` yozuvlari yuborilganini ko'rsatadi.
6. Mos xabar topilsa, bot adminga mijoz ismi, ID, telefoni, topilgan
   kalitlar ro'yxati va asl xabarga havola bilan xabar yuboradi.

### Kalit qanday ishlaydi?

- Har bir so'z = bitta kalit, umumiy kalitlar sonining ahamiyati yo'q.
- Admin belgilagan son (standart: **3**) — xabarda kalitlardan istalgan
  shuncha tasi uchrasa, qaysi kalitlar ekanligidan qat'iy nazar,
  xabar beriladi. Foiz ham, to'plam ham yo'q.

| Kalitlar: `toshkent samarqand odam mashina kerak yuk bugun`, shart: 3 | Natija |
|---|---|
| "Toshkentdan odam bor, mashina kerak" (3+ ta topildi) | ✅ xabar beradi |
| "Toshkentdan odam bor" (2 ta topildi) | ❌ bermaydi |
| "Samarqandga yuk kerak" (3 ta topildi) | ✅ xabar beradi |

Qo'shimcha: so'z tartibi va oradagi so'zlar ahamiyatsiz, katta-kichik
harf/tinish belgilari hisoblanmaydi, so'z shakllari ham taniladi
(`odam` ~ `odamlar`, `toshkent` ~ `toshkentdan`).

Eski bazadagi ko'p so'zli yozuvlar avtomatik ravishda alohida
kalit so'zlarga bo'linadi — ma'lumot yo'qolmaydi.

Maxfiy fayllar (`.env`, `*.db`, `*.session`) `.gitignore` da — ularni
hech qachon gitga qo'shmang.

### Bildirishnomadagi yuboruvchi profili

Oddiy xabarda ochiq username bo'lsa, profil uchun shu username ishlatiladi;
username bo'lmasa va yuboruvchi shaxs ekanligi tasdiqlansa, Telegram ID
havolasi ko'rsatiladi. Kanal/anonim guruh ID si shaxs ID si sifatida
ishlatilmaydi. Telegram bunday ID havolasini bot yoki oluvchi akkaunti uchun
har doim ochib bermaydi; profil ochilishi yoki yozish imkoniyati kafolat emas.
Telegram havolani rad etsa, bildirishnomani ID havolasiz, asl guruh xabari va
qolgan tugmalar bilan yuborishga uriniladi. Himoyalangan xabarlar matni
bildirishnomaga ko'chirilmaydi.

Xabar matnidagi `User ID` uchun alohida qator yoki profil tugmasi
ko'rsatilmaydi. Oddiy xabarda asl matn o'zgartirilmaydi; matndagi aniq
`User ID` raqami telefon raqami sifatida olinmaydi.

### Emoji va stikerlar

Emoji/stiker filtri va uning menyusi olib tashlangan. Xabarlar boshqa guruh,
tarif, kalit va ball tekshiruvlaridan odatdagidek o'tadi; matnsiz stikerning
o'zi kalitga mos kelmasligi mumkin. Keraksiz e'lonlar soni ko'payishi mumkin.
Eski shaxsiy filtr sozlamalari bazadan o'chirilmaydi, ammo ishlatilmaydi.

### Sessiya va difference diagnostikasi

Servis har 15 soniyada tarmoq ulanishi va (faqat Telethon 1.34.0 uchun)
update task holatini passiv tekshiradi. Birinchi holat va o'zgarishlar
`diagnostics/owner_<ID>.jsonl` ga `session_health` sifatida yoziladi;
`connection` va `update_loop` faqat oldindan belgilangan holatlardan iborat.
Task ishlashi xabar kelishini kafolatlamaydi. Noma'lum kutubxona versiyasida
update task holati `unknown`; avtomatik restart yoki tarmoq so'rovi qilinmaydi.
Manager aniq boshlagan qayta ulanish urinishlari `session_event` sifatida
qayd etiladi; tez sodir bo'lgan ichki auto-reconnectlar ko'rinmasligi mumkin.

`ChannelDifferenceTooLong` javoblari hatto tez qaytsa ham maxfiy aylanuvchi
faylga qayd etiladi. Bu xabar yo'qolganining yakuniy isboti emas; faqat javob
turi va texnik hisoblar yoziladi, xabar mazmuni, yuboruvchi, telefon yoki
session qiymati yozilmaydi. Egasi va channel IDlari sezgir: xom faylni
ulashmang. Fayllar boshqa diagnostika yozuvlari bilan birga rotatsiyalanadi.

### Bildirishnoma kechikishini ixtiyoriy o'lchash

`SCANNER_MATCH_TIMING_ENABLED=1` qo'yilsa, haqiqatan yuborishga uringan
bildirishnomalar uchun `diagnostics/owner_<ID>.jsonl` fayliga bitta
`matched_notification_timing` yozuvi qo'shiladi. O'chirilgan holat standart.
Yozuvda xabar matni, kalitlar, yuboruvchi, telefon, chat yoki xabar ID'si
saqlanmaydi; fayl nomi va yozuvda egasining ID'si bor. Vaqtlar:

- `source_to_receive_ms`: Telegram xabar vaqtidan handlerga kelguncha;
  server vaqti va Telegram timestamp aniqligiga bog'liq, manfiy ham bo'lishi mumkin.
- `before_send_ms`: handler boshlanishidan Bot API so'rovi boshlanguncha.
- `send_ms`: Bot API yuborish urinishining davomiyligi; `success` API
  qabul qilgan-qilmaganini bildiradi, telefon ekrani yoki o'qilishini emas.

Ma'lumotlar hajmi cheklangan fayllarda aylanadi; bu faqat yuborishga
urinishlar namunasi, barcha guruh xabarlari emas. Sinov tugagach o'zgaruvchini
olib tashlang va xizmatni qayta ishga tushiring. Bu o'lchov kechikish sababini
avtomatik aniqlamaydi va xabar yetkazilishini tezlashtirish kafolati emas.

### Tanlangan guruhlarda qisqa vaqt sinovi

Standartda o'chiq. Xabar tezligini guruhma-guruh solishtirish uchun 1–10
juftlik `owner_id:chat_id` formatida (vergul bilan ajratib) va majburiy UTC
muddatini belgilang. Noto'g'ri ro'yxat yoki muddatsiz, o'tgan yoki 2 soatdan
uzoq muddat bo'lsa, sinov yoqilmaydi. Muddat tugaganda avtomatik to'xtaydi;
qayta yuklanganda muddat yangilanmaydi.

Masalan, xizmat muhitida (IDlar o'rniga mahalliy natijalarni qo'ying):

```
SCANNER_GROUP_TIMING_PAIRS=111:-100111,111:-100222
SCANNER_GROUP_TIMING_UNTIL_UTC=2026-11-15T18:00:00Z
```

Adminning o'z faol guruhlarini faqat VPS terminalida ko'rish:

```
cd /root/4x40in-bot
python3 telegram_scanner/group_timing_report.py --list-admin
```

`.env` yoki terminal muhitida `ADMIN_ID` va `SCANNER_DB_PATH` to'g'ri bo'lishi
kerak. Agar xizmat bazasi boshqacha yo'lda bo'lsa, `--db` bilan ko'rsating.
Baza faqat o'qish rejimida ochiladi. Bu ro'yxatdagi ID va guruh nomlari
shaxsiy ma'lumot — ularni umumiy hisobotga yubormang. 5–10 ta turli guruhni
ongli tanlang; tizim guruh turini yoki himoyasini avtomatik tasniflamaydi.
Bir guruhdagi barcha egalar bo'yicha fan-out va urinishni ko'rish uchun har bir
`owner_id:chat_id` juftligini alohida qo'shing; allowlistga kirmagan egalar
uchun xabar mazmuni emas, umuman iz yozilmaydi.

Systemd bilan `sudo systemctl edit scanner-bot.service` orqali mavjud boshqa
sozlamalarga tegmasdan `[Service]` ostiga ikki `Environment="..."` qatorini
qo'shing va xizmatni qayta ishga tushiring. Masalan, UTC tugash vaqtini
`date -u -d '+1 hour' +%Y-%m-%dT%H:%M:%SZ` bilan oling. Tugagach o'sha ikki
qatorni olib tashlang; boshqa drop-inlarni, ayniqsa mavjud 60 soniyalik sinovni,
o'chirmang.

Hisobot: `python3 telegram_scanner/group_timing_report.py --hours 1` (ikki soatlik
sinov uchun `--hours 2`). Standart hisobot guruhlarni G1, G2 va egalarni O1, O2
kabi anonim ko'rsatadi. Faqat VPS terminalida `--show-ids` bilan egasi va chat
IDlarini ko'rish mumkin; ulashmang. Aliaslar hisobotdagi saralashga bog'liq.

Har bir tanlangan juftlik uchun guruh/akkaunt holati o'zgarishda yoki daqiqada
bir yoziladi: tasdiqlangan guruh kuzatuvi, client/ulanish/update-loop holati,
push yo'li kutilishi va fallback-poll tayinlanishi/worker holati. Xabarlar `push`, boshqa
kuzatuvchidan `shared_push` yoki `fallback_poll` manbasi bilan belgilanadi;
faqat tanlangan egalar uchun fan-out yo'naltirish yoki to'xtash kodi, filtr
bosqichi/sababi, Bot API urinishining boshlanishi va natijasi yoziladi. Guruh
bildirishnomasidagi `bsp`/`bsc` bloklash va `fb` fikr tugmalari action/outcome
kodi bilan sanaladi; callback payload yoki ovoz tanlovi saqlanmaydi. Hisobotda
Telegram timestampidan handlergacha, filtr va yuborish davomiyligi hamda
manbalar, sabablar, urinishlar va tugma natijalari bor. `success` faqat Bot API
qabul qilganini bildiradi, telefon ekranida ko'rinishini emas.

Sinov passiv: guruhga qo'shilmaydi, qo'shimcha Telegram so'rovlari yoki sinov
xabarlarini yubormaydi va ruxsatlarni o'zgartirmaydi. `SCANNER_POLL_ENABLED=0`
fallback pollingni o'chiradi; push-share yo'li esa faol guruhlar ro'yxatidan
ishlashda davom etadi.

Xom `diagnostics/group_trials/owner_*.jsonl*` yozuvlarida owner/chat/xabar
IDlari va vaqtlar bor: ularni maxfiy saqlang. Xabar matni, telefon, sessiya,
yuboruvchi, kalit so'z, xom callback ma'lumoti yoki token yozilmaydi. Har bir
owner uchun maksimum 5 ta 1 MiB fayl saqlanadi; yuqori trafikli guruhda rotatsiya
sabab butun 1–2 soatlik davr qamralmasligi mumkin. Xom faylni yubormang; hisobot
anonim bo'lsa ham, trafik andozalari shaxsiy bo'lishi mumkin. Soatlar va Telegram
timestamp aniqligi natijaga ta'sir qiladi. Test uchun faqat o'z guruhingizda
xabar yuboring. `--hours` oynasini sinov muddatiga mos tanlang.
