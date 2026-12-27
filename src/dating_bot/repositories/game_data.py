"""Seed question bank for Phase-4 games.

Content rules (PHASE1 §14): friendly/funny/deep only — no sexual, degrading
or dangerous prompts, and nothing asking for photos or personal data.
(code, category, kind, text, options, answer_index)
"""

from __future__ import annotations

GAME_QUESTIONS: list[tuple[str, str, str, str, list[str] | None, int | None]] = [
    # --- truth (friendly) ---
    ("truth_f1", "friendly", "truth", "آخرین باری که از ته دل خندیدی کی بود و چرا؟", None, None),
    ("truth_f2", "friendly", "truth", "اگر می‌توانستی یک روز را دوباره زندگی کنی، کدام روز بود؟", None, None),
    ("truth_f3", "friendly", "truth", "بهترین هدیه‌ای که تا حالا گرفتی چه بود؟", None, None),
    ("truth_f4", "friendly", "truth", "کدام مهارت را دوست داری یاد بگیری؟", None, None),
    # --- truth (funny) ---
    ("truth_h1", "funny", "truth", "خجالت‌آورترین خاطرهٔ مدرسه‌ات را تعریف کن!", None, None),
    ("truth_h2", "funny", "truth", "آخرین بار که سوتی دادی کی بود؟", None, None),
    ("truth_h3", "funny", "truth", "اگر یک ابرقدرت خنده‌دار داشتی، چه بود؟", None, None),
    ("truth_h4", "funny", "truth", "بدترین شوخی‌ای که تا حالا شنیدی چه بود؟", None, None),
    # --- truth (deep acquaintance) ---
    ("truth_d1", "deep", "truth", "چه چیزی در یک دوستی برایت از همه مهم‌تر است؟", None, None),
    ("truth_d2", "deep", "truth", "بزرگ‌ترین درسی که از یک تجربهٔ سخت گرفتی چه بود؟", None, None),
    ("truth_d3", "deep", "truth", "اگر پنج سال آینده‌ات را تصور کنی، دوست داری کجا باشی؟", None, None),
    ("truth_d4", "deep", "truth", "چه کتاب یا فیلمی اخیراً خیلی روی تو اثر گذاشت؟", None, None),
    # --- dare (safe, text-based, no photos / no personal data) ---
    ("dare_f1", "friendly", "dare", "برای طرف مقابل یک تعریف صمیمانه و واقعی بنویس.", None, None),
    ("dare_f2", "friendly", "dare", "یک آهنگ شاد را با صدای بلند بخوان یا متنش را بنویس.", None, None),
    ("dare_f3", "friendly", "dare", "سه ایموجی انتخاب کن که امروزت را توصیف کند و توضیح بده.", None, None),
    ("dare_h1", "funny", "dare", "یک جملهٔ خنده‌دار با اسم بازیکن بعدی بساز.", None, None),
    ("dare_h2", "funny", "dare", "به مدت یک دقیقه فقط با ایموجی جمله بساز (پاسخ متنی بده).", None, None),
    ("dare_h3", "funny", "dare", "یک داستان سه‌خطی کاملاً خیالی و خنده‌دار تعریف کن.", None, None),
    ("dare_d1", "deep", "dare", "یک خاطرهٔ خوب مشترک را در یک جمله آرزو کن که اتفاق بیفتد.", None, None),
    ("dare_d2", "deep", "dare", "برای رسیدن به یک هدف، قدم بعدی‌ات را همین‌جا بنویس و اعلام کن.", None, None),
    # --- this or that ---
    ("tot_1", "general", "this_or_that", "کدام را بیشتر دوست داری؟", ["صبح زود", "شب تا دیروقت"], None),
    ("tot_2", "general", "this_or_that", "کدام را انتخاب می‌کنی؟", ["سفر با قطار", "سفر با هواپیما"], None),
    ("tot_3", "general", "this_or_that", "قهوه یا چای؟", ["قهوه", "چای"], None),
    ("tot_4", "general", "this_or_that", "شهر شلوغ یا طبیعت آرام؟", ["شهر شلوغ", "طبیعت آرام"], None),
    ("tot_5", "general", "this_or_that", "فیلم یا سریال؟", ["فیلم", "سریال"], None),
    ("tot_6", "general", "this_or_that", "کتاب یا موسیقی؟", ["کتاب", "موسیقی"], None),
    # --- emoji guess (options = choices, answer_index = correct) ---
    ("emoji_1", "general", "emoji_guess", "🐘🌊 حدس بزن این ایموجی‌ها چه کلمه‌ای را می‌سازند؟", ["فیل دریایی", "موج بزرگ", "ساحل", "جزیره"], 0),
    ("emoji_2", "general", "emoji_guess", "🍕🎬 حدس بزن:", ["شام و فیلم", "پیتزا فروشی", "سینما", "رستوران"], 0),
    ("emoji_3", "general", "emoji_guess", "🌙⭐ حدس بزن:", ["شب پرستاره", "ماه و ستاره", "خواب", "آسمان"], 0),
    ("emoji_4", "general", "emoji_guess", "🚲🌧️ حدس بزن:", ["دوچرخه‌سواری در باران", "باران", "هوای ابری", "مسابقه دوچرخه"], 0),
    ("emoji_5", "general", "emoji_guess", "📚☕ حدس بزن:", ["کتاب و قهوه", "مطالعه", "کتابخانه", "کافه کتاب"], 0),
    # --- two truths and a lie (options = 3 statements, answer_index = the lie) ---
    ("tt_1", "general", "two_truths", "دو تا حقیقت و یک دروغ؛ دروغ کدام است؟", ["من یک بار در برف کمپ زده‌ام.", "من زبان ژاپنی خوانده‌ام.", "من تا حالا هواپیما سوار نشده‌ام."], 1),
    ("tt_2", "general", "two_truths", "دو تا حقیقت و یک دروغ؛ دروغ کدام است؟", ["من قهوه را تلخ دوست دارم.", "من یک بار در مسابقه برنده شدم.", "من از ارتفاع نمی‌ترسم."], 2),
    ("tt_3", "general", "two_truths", "دو تا حقیقت و یک دروغ؛ دروغ کدام است؟", ["من یک گربه دارم.", "من شنا بلد نیستم.", "من عاشق غذای تند هستم."], 1),
    ("tt_4", "general", "two_truths", "دو تا حقیقت و یک دروغ؛ دروغ کدام است؟", ["من یک بار در تئاتر بازی کردم.", "من کتاب را قبل از فیلمش خوانده‌ام.", "من هرگز برف ندیده‌ام."], 2),
    # --- compatibility quiz (options = answers; agreement is counted) ---
    ("compat_1", "general", "compatibility", "برای تعطیلات ایده‌آل، کدام را ترجیح می‌دهی؟", ["طبیعت و کمپینگ", "شهر و گشت‌وگذار", "خانه و استراحت", "سفر جاده‌ای"], None),
    ("compat_2", "general", "compatibility", "سبک موسیقی موردعلاقه‌ات نزدیک‌تر به کدام است؟", ["پاپ و شاد", "سنتی و آرام", "راک و پرهیجان", "کلاسیک"], None),
    ("compat_3", "general", "compatibility", "در یک گروه دوستانه معمولاً کدام نقش را داری؟", ["برنامه‌ریز", "شوخ‌طبع", "حامی و شنونده", "ماجراجو"], None),
    ("compat_4", "general", "compatibility", "صبح‌ها معمولاً...", ["زود بیدار می‌شوم", "دیر بیدار می‌شوم و شب فعالم"], None),
    ("compat_5", "general", "compatibility", "برای یک قرار اول دوستانه، کدام بهتر است؟", ["پیاده‌روی و گفتگو", "کافه و قهوه", "بازی و سرگرمی", "بازدید از یک جای دیدنی"], None),
]
