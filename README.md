<div dir="rtl">

# daily-github-pulse

> هر روز بدونید روی GitHub, GitLab, Gitea و Bitbucket چه داره می‌جوشه.

[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://python.org)
[![Tests](https://github.com/alisadeghiaghili/daily-github-pulse/actions/workflows/tests.yml/badge.svg)](https://github.com/alisadeghiaghili/daily-github-pulse/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Contributing](https://img.shields.io/badge/contributions-welcome-brightgreen)](CONTRIBUTING.md)

[English](README.en.md) | [Deutsch](README.de.md)

---

`daily-github-pulse` کشف trending را به یک دستور ساده تبدیل می‌کنه:

```bash
pip install -e ".[rich]"          # نصب پکیج از source
daily-github-pulse                # GitHub (پیش‌فرض)
daily-github-pulse --forge gitlab # GitLab
python -m daily_github_pulse      # همان CLI بدون نصب console script
```

یا از checkout بدون نصب:

```bash
PYTHONPATH=src python -m daily_github_pulse --forge github,gitlab
```

خروجی: repo‌هایی که **امروز** بیشترین سرعت ستاره‌گیری داشتن، به همراه نرخ رشد روزانه — نه فقط تعداد کل ستاره.

اگر `rich` نصب باشه، خروجی به صورت جدول رنگی با لینک‌های کلیکی نمایش داده می‌شه:

```
╭──────────────────────────────────────────────────────────────╮
│  🔍  Trending Repositories  — last 1 day                     │
╰──────────────────────────────────────────────────────────────╯

  #   Forge     Repository             ⭐ Stars   Δ Stars          Forks   Lang       Description
 ────────────────────────────────────────────────────────────────────────────────────────────────
  1   GITHUB    openai/openai-python   24,312   +418 ⭐ ~418/day   3,201   Python     OpenAI Python client
  2   GITHUB    astral-sh/uv           18,901   +312 ⭐ ~312/day   1,102   Rust       Fast Python package manager
```

---

## شروع سریع

```bash
git clone https://github.com/alisadeghiaghili/daily-github-pulse.git
cd daily-github-pulse
pip install -e ".[rich,wildcard]"   # نصب پکیج + خروجی رنگی + wildcard

# توصیه می‌شه: توکن GitHub اضافه کن (core: ۵۰۰۰ درخواست/ساعت، search: ۳۰ درخواست/دقیقه)
cp .env.example .env
# GITHUB_TOKEN=ghp_... را در .env ست کن

daily-github-pulse
```

همین. نیازی به تنظیمات پیچیده‌ای نیست.

---

## چند مثال واقعی

```bash
# repo‌های Python این هفته
daily-github-pulse -l python -p week

# دنبال ابزارهای LLM و agent می‌گردی؟
daily-github-pulse --bool-query '(LLM OR GPT) AND agent AND NOT benchmark'

# wildcard: analy?e → analyse OR analyze
daily-github-pulse --keywords "analy?e" --wildcard

# توسعه‌دهنده‌های در حال رشد
daily-github-pulse --developers -l python

# خروجی CSV
daily-github-pulse -l go -o csv -f results.csv

# فیلتر هوشمند با هوش مصنوعی
daily-github-pulse --keywords LLM --ai-filter --ai-filter-query "inference server آماده production"
```

> **نکته درباره خروجی CSV:** برای جلوگیری از CSV injection (formula injection)، هر سلول متنی که با `=` یا `+` یا `-` یا `@` شروع شود در خروجی با `'` پیشوند داده می‌شود. اگر CSV را برنامه‌وار مصرف می‌کنید، این پیشوند را حذف کنید.

> **هشدار wildcard:** بدون `nltk` — یا وقتی هیچ واژه‌ای منطبق نباشد — `--wildcard` قابل بسط نیست؛ ابزار هشدار می‌دهد و عبارت را عیناً جستجو می‌کند. نخستین بسط موفق، پیکرهٔ واژگانی `words` ان‌ال‌تی‌کی (حدود ۱۰ مگابایت) را یک‌بار دانلود می‌کند.

> **نکته دربارهٔ فورج‌ها:** GitLab و Gitea و Bitbucket صفحهٔ trending ندارند؛ نتایج، پرستاره‌ترین گزینه‌های بازهٔ زمانی‌اند که سمت کلاینت فیلتر می‌شوند. جستجوی Bitbucket تا حد ممکن است (API آن ترتیب‌دهی بر اساس ستاره و جستجوی متنیِ مستند ندارد). `--developers` روی GitHub کامل کار می‌کند؛ Gitea پرفالوورترین کاربرانش را برمی‌گرداند؛ GitLab تعداد فالوور منتشر نمی‌کند و Bitbucket جستجوی کاربر ندارد.

---

## چرا این ابزار؟

| مشکل | راه‌حل |
|---|---|
| GitHub trending فقط تعداد کل ستاره نشون می‌ده | **Star velocity** — نرخ واقعی رشد امروز (`⭐/day`) |
| جستجو یا هست یا نیست، بدون منطق | **Boolean search** کامل: `(LLM OR GPT) AND agent AND NOT survey` |
| `analyz*` رو باید دستی expand کنی | **Wildcard expansion** با NLTK: `analy?e` → `analyse OR analyze` |
| نتایج پر از paper و survey هست | **AI filter** — به زبان طبیعی بگو دنبال چی هستی |
| هر بار از صفر شروع می‌کنی | **Snapshot** — delta ستاره نسبت به آخرین اجرا |
| خروجی plain text خوانا نیست | **Rich UI** — جدول رنگی، لینک کلیکی، progress bar |

---

## امکانات

<details>
<summary>همه فلگ‌ها</summary>

| دسته | فلگ | توضیح |
|---|---|---|
| Forge | `--forge NAME[,NAME...]` | پلتفرم جستجو: `github` (پیش‌فرض)، `gitlab`، `gitea`، `bitbucket` |
| Forge | `--gitea-url URL` | آدرس نمونه Gitea/Codeberg |
| حالت | `--developers` | توسعه‌دهنده‌های trending به جای repo |
| فیلتر | `-l python` | زبان برنامه‌نویسی |
| فیلتر | `-p week` | بازه زمانی: `day` / `week` / `month` |
| فیلتر | `-n 20` | تعداد نتایج (پیش‌فرض: ۱۰) |
| جستجو | `--keyword TERM` | یک کلیدواژه (legacy) |
| جستجو | `--keywords A B` | چند کلیدواژه با عملگر |
| جستجو | `--keyword-op AND\|OR` | عملگر ترکیب کلیدواژه‌ها |
| جستجو | `--keyword-not A B` | حذف کلیدواژه‌ها |
| جستجو | `--bool-query 'EXPR'` | عبارت boolean کامل |
| جستجو | `--search-in name,description,readme` | محدوده جستجو |
| جستجو | `--wildcard` | wildcard با NLTK |
| خروجی | `-o json\|csv` | فرمت خروجی |
| خروجی | `-f results.csv` | ذخیره در فایل |
| snapshot | `--no-snapshot` | غیرفعال کردن velocity |
| snapshot | `--clear-snapshots` | پاک کردن تاریخچه |
| AI | `--ai-filter` | فعال‌سازی فیلتر LLM |
| AI | `--ai-filter-query "QUERY"` | توضیح هدف به زبان طبیعی |
| AI | `--ai-filter-fallback passthrough` | رفتار وقتی LLM در دسترس نیست |
| احراز هویت | env `GITHUB_TOKEN` | **روش ترجیحی** — توکن در محیط یا `.env` |
| احراز هویت | env `GITLAB_TOKEN` / `GITEA_TOKEN` | توکن GitLab / Gitea (روش ترجیحی) |
| احراز هویت | `--token TOKEN` | منسوخ — از `--help` پنهان است؛ در process list دیده می‌شود |
| سایر | `--version` | نمایش نسخه |

</details>

---

## خروجی Rich (اختیاری)

`rich` به عنوان یک dependency پیشنهادی در `pyproject.toml` (اکسترا `rich`) قرار داره. اگر نصب باشه:

- جداول رنگی با border گرد
- لینک‌های کلیکی روی نام repo و developer
- رنگ‌بندی زبان‌ها (Python → زرد، Rust → قرمز، Go → آبی‌فیروزه‌ای، ...)
- Δ stars به رنگ سبز (مثبت) یا قرمز (منفی)
- Progress bar برای مرحله AI filter

بدون `rich`، ابزار دقیقاً مثل قبل کار می‌کنه (plain-text fallback).

```bash
pip install rich   # یه بار کافیه
```

---

## Star Velocity چطور کار می‌کنه؟

هر بار که ابزار اجرا می‌شه، تعداد ستاره‌ها در `~/.daily-github-pulse/snapshots.json` ذخیره می‌شه. دفعه بعد دو عدد نشون داده می‌شه:

- **Δ raw** — کل ستاره‌های گرفته‌شده از آخرین snapshot
- **~N ⭐/day** — نرخ روزانه time-normalized (حتی بعد از چند هفته هم معنادار می‌مونه)

```bash
# snapshot این اجرا رو ذخیره نکن
daily-github-pulse --no-snapshot

# همه snapshot‌ها رو پاک کن
daily-github-pulse --clear-snapshots
```

---

## AI Filter — تنظیم backend

از هر LLM سازگار با OpenAI API پشتیبانی می‌کنه:

```env
# OpenAI (پیش‌فرض)
AI_PROVIDER=openai
AI_MODEL=gpt-4o-mini
AI_API_KEY=sk-...

# Ollama محلی
AI_BASE_URL=http://localhost:11434/v1
AI_MODEL=llama3.2
AI_API_KEY=ollama

# Claude (Anthropic)
AI_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_MODEL=claude-haiku-4-5
```

| `--ai-filter-fallback` | رفتار وقتی LLM در دسترس نیست |
|---|---|
| `fail` (پیش‌فرض) | خروج با خطا |
| `passthrough` | هشدار + نمایش همه نتایج بدون فیلتر |

---

## محدودیت نرخ GitHub

| حالت | Search API | Core API |
|---|---|---|
| بدون توکن | ۱۰ درخواست/دقیقه | ۶۰ درخواست/ساعت |
| با توکن | ۳۰ درخواست/دقیقه | ۵۰۰۰ درخواست/ساعت |

`--developers` علاوه بر جستجو، برای هر نتیجه یک درخواست پروفایل هم می‌زند (حداکثر `-n` درخواست اضافه در هر اجرا).

دریافت توکن: [github.com/settings/tokens](https://github.com/settings/tokens)

---

## تست‌ها

```bash
pip install pytest
pytest tests/ -v
```

**بیش از ۳۸۰ تست**، بدون نیاز به اینترنت (API کاملاً mock شده).

| فایل تست | پوشش |
|---|---|
| `tests/test_github_repo.py` | همه توابع اصلی، search، boolean، wildcard، snapshot |
| `tests/test_rich_display.py` | همه توابع `rich_display.py`، rich و fallback paths |
| `tests/test_github.py` / `test_gitlab.py` / `test_gitea.py` / `test_bitbucket.py` | کلاینت‌های forge |
| `tests/test_stage0_stability.py` | entry point، velocity چندفورجی، AI filter adapter |
| `tests/test_stage2_api.py` | SearchQuery، HTTP rate-limit، snapshot prune، token deprecation، سیم‌کشی CLI و مسیرهای خطا |
| `tests/test_export.py` | سازندهٔ ردیف‌های خروجی، JSON/CSV، فرار از CSV injection |
| `tests/test_ai_filter.py` | فیلتر LLM — پیکربندی، پروایدرها، fallbackها |
| `tests/test_compat_shims.py` | shimهای ریشه هم‌ارزِ پکیج می‌مانند |

---

## مشارکت

راهنمای کامل در [CONTRIBUTING.md](CONTRIBUTING.md)

---

## لایسنس

[MIT](LICENSE)

</div>
