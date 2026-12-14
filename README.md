# الحكواتي — صوت مصري عصري للـ NVDA

إضافة لـ NVDA بتدي صوت عربي مصري شغال **من غير إنترنت** على ويندوز. الصوت مش صوت فصحى
متكلّف: بيقرا بالطريقة اللي الناس بتتكلم بيها في مصر، وبيقرا العربي والإنجليزي والمخلوط
بينهم بنفس الصوت.

**Voice: Egyptian Arabic (Cairene), offline, for NVDA.**

---

## بالعربي

### إيه اللي بتعمله

- **صوتين مصريين**: مصري — راجل، ومصري — ست.
- **شغال أوفلاين**: بعد أول تنزيل للصوت مفيش أي اتصال بالإنترنت.
- **عربي وإنجليزي ومخلوط**: «افتح الملف اللي على الـ desktop» بتتقرا زي ما هي.
- **قاموس نطق**: تضيف أي كلمة وتقولها إزاي، وتصدّره وتستورده.
- **كل الأوامر من قائمة NVDA**: NVDA + N، التفضيلات، الحكواتي. الإضافة مش بتحجز أي اختصار على الكيبورد.

### المتطلبات

- NVDA **2024.2** أو أحدث (آخر نسخة اتجرّبت عليها: **2026.2**).
- ويندوز 10 أو 11، 64 بت.
- مساحة فاضية حوالي **200 ميجا** (الصوت نفسه بينزل مرة واحدة، حوالي 68 ميجا مضغوط).
- اتصال بالإنترنت **مرة واحدة** أول ما تختار الصوت، عشان ينزّل حزمة الصوت.

### التركيب

1. نزّل ملف `alhakawati-0.9.54.nvda-addon` من صفحة الإصدارات.
2. افتح الملف، ووافق على التركيب، وأعد تشغيل NVDA.
3. NVDA + N ← التفضيلات ← الحكواتي ← تنزيل الصوت المصري. استنى لحد ما يخلص.
4. NVDA + Ctrl + S ← اختار «الحكواتي» من قائمة الأصوات ← اختار «مصري — راجل» أو «مصري — ست».

### إعدادات الصوت

كلها في نافذة إعدادات الصوت (NVDA + Ctrl + S) تحت اسم الحكواتي:

- **السرعة، النبرة، مستوى الصوت**: زي أي صوت تاني في NVDA.
- **تفخيم مطوّل**: بيطوّل الحركة اللي بعد حروف ط ض ص ظ. شغال افتراضيًا.
- **همزة الوصل مصري**: بيشيل الهمزة اللي قبل الكلمة اللي بتبدأ بألف من غير همزة («استنى»، «اتنين»، «اللي»).
- **طول السكوت**: من صفر لـ150 في المية. 100 هي الافتراضي.

### حدود الصوت

الصوت مبني على موديل صغير شغال على المعالج، وده اللي بيخليه سريع. المقابل إن فيه حاجتين
مش بيقدر يعملهم، وهما حدود الموديل مش عيب في الإضافة:

- **التفخيم**: ط ض ص ظ بتتقال بحرف مطبّق في المصري. الموديل مفيهوش الأصوات دي، فبيغلّظ
  الحركة اللي بعدها بدل ما يطبّق الحرف نفسه.
- **الشدّة**: الحرف المضاعف بيتقال أطول شوية بس، والحركة الطويلة أطول من القصيرة بحوالي 12%.

### الترخيص

كود الإضافة: **GPL-3.0-or-later**. المكونات الخارجية وتراخيصها في
[THIRD-PARTY.txt](THIRD-PARTY.txt) و[LICENSES/](LICENSES/).

### بناء الإضافة من المصدر

```bash
python3 tools/build_addon.py
# بيكتب dist/alhakawati-<version>.nvda-addon
```

---

## In English

### What it is

An NVDA synthesizer add-on that speaks **Egyptian Arabic**, offline, on Windows.
Two voices (male and female), Arabic + English + mixed text with the same voice,
a user-editable pronunciation dictionary, and no keyboard shortcut taken from NVDA.

### Requirements

- NVDA **2024.2** or newer (last tested on **2026.2**).
- Windows 10 or 11, 64-bit.
- About **200 MB** free disk space (the voice is a one-time ~68 MB download).
- An internet connection **once**, when you first pick the voice.

### Install

1. Download `alhakawati-0.9.54.nvda-addon` from the releases page.
2. Open it, accept the install, restart NVDA.
3. NVDA + N → Preferences → الحكواتي → download the Egyptian voice. Wait for it to finish.
4. NVDA + Ctrl + S → pick «الحكواتي» in the synthesizer list → pick a voice.

### Known limits of the voice model

- **Emphasis**: Egyptian ط ض ص ظ are pharyngealised consonants. The model has no such
  sounds, so it backs the following vowel instead of changing the consonant itself.
- **Gemination**: a doubled consonant is only about 21% longer than a single one, and a
  long vowel about 12% longer than a short one — audible, but weaker than real speech.

### Licence

The add-on code is **GPL-3.0-or-later**. Third-party components and their licences are in
[THIRD-PARTY.txt](THIRD-PARTY.txt) and [LICENSES/](LICENSES/).

### Build

```bash
python3 tools/build_addon.py
# writes dist/alhakawati-<version>.nvda-addon
```
