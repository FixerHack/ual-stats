# ual-stats: монітор інтересу до бренду «Українська Академія Лідерства» (ual.ua)

Щоденний збір пошукового інтересу до **Української Академії Лідерства / Ukrainian Leadership Academy**
(Україна, `uk-UA`) з публікацією дашборду на GitHub Pages.

Запити: **ual.ua, уал, ual, ula, юал, ual ua, Українська Академія Лідерства,
Ukrainian Leadership Academy, академія лідерства**.

**Як підключити кожне джерело крок за кроком: [SETUP.md](SETUP.md).**

| Джерело | Що збирає | Потрібні ключі |
|---|---|---|
| Google Trends (pytrends) | динаміка за 12 міс. і 7 днів, області, related queries | — |
| Google Search Console | запити, покази, кліки, CTR, позиції | сервісний акаунт (опційно) |
| Instagram Graph API | пости за 24 год за хештегами | `IG_USER_ID` + `META_ACCESS_TOKEN` (опційно) |
| Facebook Graph API | метрики **власної** сторінки | `FB_PAGE_ID` + `FB_PAGE_TOKEN` (опційно) |

Джерело без ключів пропускається без помилки. Збій одного джерела не зупиняє інші.

## Структура

```
collector/
  trends.py      # pytrends: пачки ≤5 слів + якірне слово, retry/backoff на 429, паузи 20–60 с
  gsc.py         # Search Console API
  instagram.py   # Instagram Graph API (тільки офіційне API)
  facebook.py    # Facebook Graph API (тільки власна сторінка)
  meta.py        # спільний клієнт Graph API, токен не потрапляє в логи
config.py        # налаштування з env, часовий пояс Europe/Kyiv
storage.py       # data/*.csv з дедуплікацією за (дата + ключове слово …)
report.py        # docs/index.html: Jinja2 + Plotly (CDN)
templates/index.html.j2
main.py          # запускає все, коди виходу 0/1/2
scripts/run_local.sh  # локальний fallback: збір + commit + push
.github/workflows/update.yml
```

## Локальний запуск

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # за потреби заповніть ключі
python main.py          # повний збір (~10–15 хв через паузи)
python main.py --fast   # короткі паузи 2–5 с (вищий ризик 429)
python main.py --only trends
python main.py --skip trends
python main.py --report-only   # тільки перегенерувати docs/index.html
open docs/index.html
```

Коди виходу: `0` все гаразд, `1` звіт не згенеровано, `2` звіт є, але якесь джерело впало.

## Як працює порівняння між пачками

Google Trends приймає не більше 5 слів за запит, і кожна відповідь нормується від 0 до 100
окремо. Тому в кожну пачку додається спільне **якірне слово** (`TRENDS_ANCHOR`, за замовчуванням
`уал`), а значення пачки множаться на `mean(якір у 1-й пачці) / mean(якір у цій пачці)`.
У CSV лишаються і сирі значення (`value_raw`), і зведені (`value`, `factor`, `normalized`).

Якір має бути зі стабільним ненульовим обсягом. Під час першого реального збору `уал` мав
ненульові значення в 10 тижнях з 52, а `ual` лише в 3, тому якорем обрано `уал`. Якщо колонка
`normalized` у CSV часто `False`, тобто якір у пачці нульовий, спробуйте інший якір через `TRENDS_ANCHOR`.
Слова з дуже низьким обсягом (наприклад, `ual.ua`) Google Trends може постійно віддавати як 0.

## ⚠️ Шум у даних: «ual» означає ще й United Airlines

`ual` — біржовий тікер United Airlines (NASDAQ: UAL), тому частина запитів навіть в Україні
до ual.ua стосунку не має. Що зроблено:

- `ual` позначено як шумне слово (`TRENDS_NOISY_KEYWORDS`): його немає на основному графіку,
  в KPI та регіонах, і він показаний на **окремому** графіку з попередженням;
- `geo=UA` прибирає більшість американського трафіку, але не весь;
- для уточнення можна задати категорію: `TRENDS_CATEGORY=<id>` (0 = всі категорії).
  Категорія застосовується до всіх слів, тож порівнюйте результати;
- related queries для `ual` теж позначені як «шум»: там видно, про що насправді шукають.

`ula` теж неоднозначне (наприклад, United Launch Alliance), за потреби додайте його в
`TRENDS_NOISY_KEYWORDS=ual,ula`.

## ⚠️ Google Trends і GitHub Actions: 429

Google Trends часто блокує IP-адреси GitHub Actions (HTTP 429 Too Many Requests). Колектор
робить випадкові паузи 20–60 с, повторює запити з exponential backoff і перестає звертатися до
Trends, щойно ліміт вичерпано. Дані з інших джерел при цьому зберігаються, сторінка
перегенерується, а job завершується з помилкою, щоб збій було видно.

**Fallback:** запустіть збір локально зі свого IP і запуште результат:

```bash
./scripts/run_local.sh
```

Скрипт створює venv, запускає `main.py`, комітить `data/` і `docs/` та пушить. Push у `docs/**`
запускає workflow, який тільки деплоїть Pages, без повторного збору. На macOS можна поставити
його в `cron`/`launchd` як щоденну задачу.

## Ініціалізація репозиторію та GitHub Pages

```bash
git init -b main
git add .
git commit -m "Initial commit: ual.ua stats monitor"
gh repo create ual-stats --public --source=. --push
```

Увімкнути Pages з джерелом «GitHub Actions» (workflow деплоїть через `actions/deploy-pages`):

```bash
gh api -X POST "repos/{owner}/{repo}/pages" -f build_type=workflow
```

або в UI: **Settings → Pages → Build and deployment → Source: GitHub Actions**.

Перший запуск вручну:

```bash
gh workflow run update.yml
gh run watch
```

Сайт буде за адресою `https://<user>.github.io/ual-stats/`.

> Альтернатива без Actions-деплою: **Settings → Pages → Deploy from a branch → `main` / `/docs`**.
> Тоді кроки `configure-pages / upload-pages-artifact / deploy-pages` у workflow можна видалити.

## Секрети (GitHub Secrets)

```bash
gh secret set GSC_CREDENTIALS_JSON < service-account.json
gh secret set GSC_SITE_URL --body "sc-domain:ual.ua"
gh secret set META_ACCESS_TOKEN
gh secret set IG_USER_ID
gh secret set FB_PAGE_ID
gh secret set FB_PAGE_TOKEN
```

Необов'язкові змінні (не секрети): `gh variable set TRENDS_ANCHOR --body "академія лідерства"`, а також
`TRENDS_KEYWORDS` і `TRENDS_NOISY_KEYWORDS`.

### Search Console
1. Google Cloud: створіть сервісний акаунт, увімкніть **Google Search Console API**, створіть JSON-ключ.
2. Search Console → ресурс ual.ua → **Налаштування → Користувачі** → додайте e-mail сервісного акаунта (доступ «Обмежений» достатній).
3. `GSC_SITE_URL`: `sc-domain:ual.ua` для доменного ресурсу або `https://ual.ua/` для URL-префікса.

### Instagram
Потрібні Instagram Business/Creator акаунт, прив'язаний до сторінки Facebook, і застосунок Meta з
`instagram_basic` та доступом **Instagram Public Content Access**. Обмеження API: не більше 30 унікальних
хештегів за 7 днів, а `recent_media` повертає лише пости за останні 24 год. Тому графік показує
«нові пости за добу», а не загальну кількість. Скрапінгу немає.

### Facebook
Тільки власна сторінка, з Page access token. Поля `followers_count` і `fan_count` збираються завжди.
Insights-метрики задаються через `FB_INSIGHT_METRICS`, бо Meta регулярно деприкейтить метрики.

## Дані

- `data/trends_12m.csv`, `data/trends_7d.csv`: `date, keyword, value_raw, value, batch, factor, normalized, fetched_at`
- `data/regions.csv`: `date, region, keyword, value, …`
- `data/related.csv`: `date, keyword, kind (top|rising), query, value`
- `data/gsc.csv`, `data/instagram.csv`, `data/facebook.csv`
- `data/status.json`: стан кожного джерела та час останнього успіху

Дедуплікація йде за ключем (дата + ключове слово …), новіші значення перезаписують старі: Trends
перераховує шкалу при кожному запиті. Копії CSV публікуються в `docs/data/` для кнопки завантаження.
