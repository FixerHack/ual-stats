# Підключення джерел статистики

Інструкція для репозиторію `FixerHack/ual-stats`. Кожен розділ самодостатній: підключайте лише
потрібні джерела. Джерело без ключів просто пропускається, у блоці «Стан джерел» на сайті воно
матиме статус «не налаштовано».

| # | Частина | Обов'язково | Що потрібно | Час |
|---|---|---|---|---|
| 1 | [GitHub Pages і Actions](#1-github-pages-і-actions) | так | репозиторій | 5 хв |
| 2 | [Google Trends](#2-google-trends) | так | нічого | 0 хв |
| 3 | [Локальний запуск (fallback)](#3-локальний-запуск-fallback-для-google-trends) | рекомендовано | Mac із Python 3.11+ | 10 хв |
| 4 | [Google Search Console](#4-google-search-console) | ні | доступ власника до ual.ua в GSC | 15 хв |
| 5 | [Instagram](#5-instagram) | ні | Instagram Business/Creator, сторінка Facebook, Meta App | 30–60 хв + рев'ю Meta |
| 6 | [Facebook](#6-facebook) | ні | права адміністратора сторінки | 20 хв |
| 7 | [Ключові слова та хештеги](#7-ключові-слова-та-хештеги) | ні | — | 2 хв |

Секрети (ключі й токени) зберігаються лише в **GitHub → Settings → Secrets and variables → Actions**
або в локальному `.env`, який не комітиться. Ніколи не додавайте їх у файли репозиторію.

---

## 1. GitHub Pages і Actions

Статус: вже налаштовано (репозиторій публічний, Pages збирається з GitHub Actions).

Якщо потрібно налаштувати заново:

1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. **Settings → Actions → General → Workflow permissions → Read and write permissions**, щоб
   workflow міг комітити `data/` і `docs/`.
3. Перший запуск: **Actions → Update ual.ua stats → Run workflow** або з терміналу:
   ```bash
   gh workflow run update.yml -R FixerHack/ual-stats
   ```
4. Сайт: https://fixerhack.github.io/ual-stats/

**Розклад:** щодня о 05:17 UTC (07:17 за Києвом узимку, 08:17 улітку). Змінити його можна в
`.github/workflows/update.yml`, рядок `cron`.

**Перевірка:** у вкладці Actions останній запуск зелений, а на сайті в блоці «Останнє оновлення»
стоїть сьогоднішня дата.

---

## 2. Google Trends

Ключі не потрібні, джерело працює одразу.

**Що збирається:** динаміка за 12 місяців (по тижнях), за 7 днів (по годинах), інтерес за областями
та пов'язані запити (related queries).

**Відома проблема:** Google часто блокує IP-адреси GitHub Actions (помилка 429 Too Many Requests).
Тоді на сайті Trends має статус «частково» або «помилка», а запуск у вкладці Actions червоний.
Інші джерела при цьому все одно оновлюються. Рішення описане в розділі 3.

**Налаштування** (необов'язково, через **Settings → Secrets and variables → Actions → Variables**):

| Змінна | За замовчуванням | Призначення |
|---|---|---|
| `TRENDS_KEYWORDS` | див. розділ 7 | список запитів через кому |
| `TRENDS_ANCHOR` | `уал` | якірне слово для порівняння між пачками |
| `TRENDS_NOISY_KEYWORDS` | `ual` | слова на окремому графіку (United Airlines) |

---

## 3. Локальний запуск (fallback для Google Trends)

Запуск з вашого домашнього IP рідко отримує 429.

### Одноразовий запуск

```bash
cd ~/Desktop/projects/ual-stats
git pull
./scripts/run_local.sh
```

Скрипт створює `.venv` (якщо його немає), встановлює залежності, запускає збір (10–15 хв), комітить
`data/` і `docs/` та пушить. Push автоматично деплоїть сайт.

Пушить скрипт тільки тоді, коли `git push` працює з цієї папки без пароля, тобто коли налаштовано SSH-ключ
або `gh auth login`.

### Щоденний автозапуск на Mac (launchd)

1. Створіть файл `~/Library/LaunchAgents/ua.ual.stats.plist`:
   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
     <key>Label</key><string>ua.ual.stats</string>
     <key>ProgramArguments</key>
     <array>
       <string>/bin/bash</string>
       <string>-lc</string>
       <string>cd ~/Desktop/projects/ual-stats &amp;&amp; git pull --rebase &amp;&amp; ./scripts/run_local.sh</string>
     </array>
     <key>StartCalendarInterval</key>
     <dict><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
     <key>StandardOutPath</key><string>/tmp/ual-stats.log</string>
     <key>StandardErrorPath</key><string>/tmp/ual-stats.log</string>
   </dict>
   </plist>
   ```
2. Увімкніть його:
   ```bash
   launchctl load ~/Library/LaunchAgents/ua.ual.stats.plist
   ```
3. Лог буде в `/tmp/ual-stats.log`. Якщо Mac спав о 10:00, launchd запустить задачу після пробудження.

Щоб вимкнути: `launchctl unload ~/Library/LaunchAgents/ua.ual.stats.plist`.

---

## 4. Google Search Console

Дає реальні цифри з Google-пошуку по сайту ual.ua: за якими запитами його знаходять, скільки показів,
кліків і яка середня позиція. Це найточніше джерело, бо дані йдуть безпосередньо з вашого сайту.

**Потрібно:** права власника ресурсу ual.ua у Search Console. Якщо сайт ще не підтверджено, зробіть
це на https://search.google.com/search-console (найпростіше через DNS-запис TXT у реєстратора домену).

### Кроки

1. **Створіть проєкт у Google Cloud**
   https://console.cloud.google.com → вибір проєкту зверху → **New project** → назва, наприклад, `ual-stats`.

2. **Увімкніть API**
   **APIs & Services → Library**, знайдіть **Google Search Console API** і натисніть **Enable**.

3. **Створіть сервісний акаунт**
   **IAM & Admin → Service accounts → Create service account** → назва `ual-stats-reader` →
   **Done**. Ролі в Google Cloud не потрібні.

4. **Створіть JSON-ключ**
   Відкрийте сервісний акаунт → **Keys → Add key → Create new key → JSON**. Файл завантажиться
   автоматично. Зберігайте його в надійному місці і не комітьте.
   Скопіюйте e-mail акаунта, він має вигляд `ual-stats-reader@<project>.iam.gserviceaccount.com`.

   Якщо створення ключа заблоковане політикою організації (`iam.disableServiceAccountKeyCreation`),
   створіть проєкт в особистому акаунті Google, а не в організаційному.

5. **Дайте сервісному акаунту доступ у Search Console**
   Search Console → ресурс ual.ua → **Налаштування → Користувачі й дозволи → Додати користувача** →
   вставте e-mail сервісного акаунта → дозвіл **Обмежений** → **Додати**.

6. **Визначте назву ресурсу**
   - доменний ресурс (у списку показується як `ual.ua`): `sc-domain:ual.ua`
   - ресурс з префіксом URL (`https://ual.ua/`): `https://ual.ua/` зі слешем у кінці

7. **Додайте секрети в GitHub**
   ```bash
   gh secret set GSC_CREDENTIALS_JSON -R FixerHack/ual-stats < ~/Downloads/<файл-ключа>.json
   ```
   ```bash
   gh secret set GSC_SITE_URL -R FixerHack/ual-stats --body "sc-domain:ual.ua"
   ```

8. **Для локального запуску** додайте в `.env`:
   ```
   GOOGLE_APPLICATION_CREDENTIALS=/повний/шлях/до/ключа.json
   GSC_SITE_URL=sc-domain:ual.ua
   ```

### Перевірка

```bash
.venv/bin/python main.py --only gsc
```

Успіх: у логу рядок `GSC sc-domain:ual.ua: N рядків`, на сайті з'являється блок «Google Search Console».

| Помилка | Причина |
|---|---|
| `403 User does not have sufficient permission` | сервісний акаунт не додано в GSC (крок 5) або неправильний `GSC_SITE_URL` |
| `403 ... API has not been used in project` | API не ввімкнено (крок 2) |
| 0 рядків | сайт новий або дані ще не з'явилися; GSC має затримку 2–3 дні |

---

## 5. Instagram

Рахує, скільки нових публікацій з'явилося за 24 години за хештегами (#уал,
#українськаакадеміялідерства тощо). Використовується **лише офіційне Instagram Graph API**, без
скрапінгу.

**Обмеження Meta:**
- API віддає пости лише за останні 24 години, тому графік показує «публікацій за добу»;
- не більше **30 унікальних хештегів за 7 днів** на акаунт;
- для пошуку за хештегами потрібна функція **Instagram Public Content Access**. Щоб застосунок
  працював у режимі Live, її може знадобитися пройти через App Review.

### Що потрібно заздалегідь
- Instagram-акаунт академії типу **Business** або **Creator**
  (Instagram → Налаштування → Тип акаунта та інструменти);
- **сторінка Facebook**, до якої прив'язано цей Instagram
  (Meta Business Suite → Налаштування → Акаунти → Акаунти Instagram);
- особистий акаунт Facebook з правами адміністратора цієї сторінки.

### Кроки

1. **Створіть застосунок Meta**
   https://developers.facebook.com/apps → **Create app** → тип **Business** → назва `ual-stats`.

2. **Додайте продукт Instagram**
   У застосунку: **Add product → Instagram → Set up** → варіант **API setup with Facebook login**.

3. **Отримайте токен користувача**
   https://developers.facebook.com/tools/explorer → виберіть свій застосунок → **User Token** →
   додайте дозволи: `instagram_basic`, `pages_show_list`, `pages_read_engagement`,
   `business_management` → **Generate Access Token** → підтвердіть доступ до сторінки та Instagram.

4. **Обміняйте його на довгостроковий токен (60 днів)**
   App ID та App Secret знаходяться в **App settings → Basic**. Запит:
   ```
   https://graph.facebook.com/v21.0/oauth/access_token?grant_type=fb_exchange_token&client_id=APP_ID&client_secret=APP_SECRET&fb_exchange_token=КОРОТКИЙ_ТОКЕН
   ```
   Відкрийте його в браузері; поле `access_token` у відповіді і є довгостроковий токен.
   Не надсилайте це посилання нікому: у ньому секрет застосунку.

   **Безстроковий варіант (рекомендовано):** Meta Business Suite → **Налаштування компанії →
   Користувачі → Системні користувачі** → створіть системного користувача → призначте йому
   застосунок, сторінку й Instagram-акаунт → **Generate token** з тими самими дозволами,
   «Термін дії: ніколи». Такий токен не треба оновлювати кожні 60 днів.

5. **Дізнайтеся IG_USER_ID**
   У Graph API Explorer виконайте `GET me/accounts`, знайдіть свою сторінку і скопіюйте її `id`.
   Потім виконайте `GET <id сторінки>?fields=instagram_business_account`. Число в
   `instagram_business_account.id` і є `IG_USER_ID`. Це не username і не ID із профілю Instagram.

6. **Увімкніть Instagram Public Content Access**
   У застосунку: **App Review → Permissions and features** → **Instagram Public Content Access** →
   **Request**. Поки застосунок у режимі Development, пошук за хештегами зазвичай працює для
   адміністраторів застосунку. Якщо отримуєте помилку доступу, функцію треба пройти через рев'ю.

7. **Додайте секрети в GitHub** (команда попросить вставити значення):
   ```bash
   gh secret set IG_USER_ID -R FixerHack/ual-stats
   ```
   ```bash
   gh secret set META_ACCESS_TOKEN -R FixerHack/ual-stats
   ```

8. **Для локального запуску** додайте в `.env`: `IG_USER_ID=...` і `META_ACCESS_TOKEN=...`.

### Перевірка

```bash
.venv/bin/python main.py --only instagram
```

Успіх: рядки `Instagram #уал: N постів за 24 год` у логу, на сайті з'являється графік Instagram.

| Помилка | Причина |
|---|---|
| `OAuthException 190` | токен прострочений або неправильний: повторіть крок 4 |
| `OAuthException 10` / `200` | немає дозволу або Public Content Access (крок 6) |
| `хештег #... не знайдено` | за цим хештегом ще немає публікацій |
| `code 4` / `17` | ліміт запитів або 30 хештегів за тиждень: зменшіть `IG_HASHTAGS` |

---

## 6. Facebook

Знімає щоденний зріз метрик **власної сторінки** академії: кількість підписників і вподобань,
а за бажанням ще й insights. Чужі сторінки й пошук по Facebook Graph API не дозволяє, і скрапінгу
тут немає.

### Кроки

1. **Застосунок Meta:** можна використати той самий, що й для Instagram (розділ 5, крок 1).

2. **Токен користувача** в Graph API Explorer з дозволами `pages_show_list`,
   `pages_read_engagement`, `read_insights` (див. розділ 5, кроки 3–4) → обміняйте на довгостроковий.

3. **Отримайте токен сторінки, який не прострочується**
   У Graph API Explorer з **довгостроковим** токеном користувача виконайте `GET me/accounts`.
   Для потрібної сторінки скопіюйте:
   - `id` — це `FB_PAGE_ID`;
   - `access_token` — це `FB_PAGE_TOKEN`. Токен сторінки, отриманий з довгострокового токена
     користувача, не має терміну дії.

   Альтернатива: токен системного користувача (розділ 5, крок 4) з доступом до сторінки.

4. **Додайте секрети в GitHub:**
   ```bash
   gh secret set FB_PAGE_ID -R FixerHack/ual-stats
   ```
   ```bash
   gh secret set FB_PAGE_TOKEN -R FixerHack/ual-stats
   ```

5. **Insights-метрики (необов'язково).** Meta регулярно змінює й деприкейтить назви метрик, тому
   за замовчуванням збираються лише `followers_count` і `fan_count`. Щоб додати метрики, перевірте
   актуальні назви в документації Page Insights і задайте змінну, наприклад:
   ```bash
   gh variable set FB_INSIGHT_METRICS -R FixerHack/ual-stats --body "page_post_engagements"
   ```

### Перевірка

```bash
.venv/bin/python main.py --only facebook
```

Успіх: рядок `Facebook '<назва сторінки>': N метрик` у логу, на сайті з'являється графік Facebook.

| Помилка | Причина |
|---|---|
| `OAuthException 190` | токен прострочений: беріть токен сторінки з довгострокового токена користувача |
| `(#100) ... insights metric` | метрику деприкейтнуто: приберіть її з `FB_INSIGHT_METRICS` |
| `(#10)` / `(#200)` | у токені немає `pages_read_engagement` або `read_insights` |

---

## 7. Ключові слова та хештеги

**Поточні запити Google Trends:**
`ual.ua`, `уал`, `ual`, `ula`, `юал`, `ual ua`, `Українська Академія Лідерства`,
`Ukrainian Leadership Academy`, `академія лідерства`.

**Поточні хештеги Instagram:**
`ual`, `уал`, `ualua`, `юал`, `українськаакадеміялідерства`, `ukrainianleadershipacademy`,
`академіялідерства`.

Змінити списки можна без правок коду, через GitHub Variables:

```bash
gh variable set TRENDS_KEYWORDS -R FixerHack/ual-stats --body "ual.ua,уал,Українська Академія Лідерства,Ukrainian Leadership Academy,академія лідерства"
```

Хештеги змінюються так само:

```bash
gh variable set IG_HASHTAGS -R FixerHack/ual-stats --body "уал,українськаакадеміялідерства,ukrainianleadershipacademy"
```

**Поради:**
- Кожні 4 нові слова в Trends додають ще одну пачку, тобто 6 запитів до Google і вищий ризик 429.
- Якірне слово (`TRENDS_ANCHOR`) має бути в списку і мати стабільний ненульовий обсяг.
- Великі й малі літери для Google Trends не важливі.
- Для Instagram хештеги пишуться без `#` і без пробілів.

---

## Загальна перевірка

| Що | Де дивитися |
|---|---|
| Чи пройшов щоденний запуск | GitHub → Actions → Update ual.ua stats |
| Стан кожного джерела | сайт → «Відкриті дані» → «Стан джерел», або `data/status.json` |
| Сирі дані | сайт → кнопки CSV, або папка `data/` у репозиторії |
| Повний запуск локально | `.venv/bin/python main.py` (код 0 означає OK, 2 — якесь джерело впало) |
