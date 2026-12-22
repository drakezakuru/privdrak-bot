# Private Channel Access Bot (Tribute / CryptoBot / Lolz / Stars)

Telegram-бот для продажи доступа в закрытый канал. Платёжные провайдеры (Tribute,
CryptoBot, Lolz, Telegram Stars) используются только как кассы, а доступом управляет
сам бот: выдаёт join-request ссылку, одобряет вход по активной подписке, продлевает
срок и кикает только тех, кого пригласил сам.

Писался под платный приватный канал, но всё личное вынесено в `.env`: токен, ID
канала, админы, платёжные ключи, ссылки на документы и поддержку.

## Что умеет

- продаёт подписку на 30 / 90 / 365 дней и любые другие тарифы из БД;
- принимает оплату через **Tribute Shop API**, **CryptoBot**, **Lolz / LZT Market**,
  **xRocket Pay**, **Telegram Stars** и опционально **Bitget** (автопроверка крипто-депозитов);
- на кнопках оплаты сразу показывает цену в валюте провайдера и помечает тарифы
  `🔥 оптимальный` / `💎 выгоднее всего`;
- **реферальная программа**: `/ref`, ссылка `?start=ref<id>`, бонус днями за оплатившего;
- **промокоды**: подарочные (`days`), процентные (`discount`) и фиксированные (`fixed`);
- **скидки на первую покупку** по тарифам (по умолчанию `quarterly=20,yearly=40`);
- **отзывы**: покупатели и участники канала могут оставить отзыв, админ модерирует;
- раздел «📄 Документы»: политика, соглашение, поддержка (ссылки из `.env`);
- выдаёт постоянную join-request ссылку и одобряет заявку только при активной подписке;
- продлевает доступ по вебхукам, суммируя новый срок с оставшимися днями;
- снимает доступ по истечении срока + `GRACE_HOURS`;
- кикает только `origin='bot'` (кого пригласил сам); чужих (Tribute/админ) не трогает;
- возвращает в канал, если человека кикнул кто-то другой, а доступ ещё оплачен;
- напоминает о конце подписки за 3 и 1 день;
- проверяет подписи вебхуков: `trbt-signature` (Tribute), HMAC-SHA256
  `crypto-pay-api-signature` (CryptoBot), `x-secret-key` (Lolz);
- идемпотентен: ledger платежей не даёт повторному вебхуку продлить доступ дважды;
- сам перепроверяет pending-заказы через API провайдера, если вебхук потерялся;
- **тизер-канал** (опционально): маскированные превью ключей/разборов и ежедневный
  дайджест; OCR скриншотов, LLM-сжатие и подтверждение черновиков админом;
- **ежедневный пост дохода** в публичный канал (опционально, отключается пустым
  `REVENUE_CHANNEL`);
- премиум-эмодзи и цветные кнопки с fallback, если Telegram их отклонил.

## Требования

| Что | Версия | Зачем |
|---|---|---|
| Python | 3.11+ | рантайм |
| SQLite | встроен | хранение заказов, подписок, участников |
| HTTPS-домен | — | Telegram и платёжные вебхуки требуют HTTPS |
| Tribute / CryptoBot / Lolz / Stars | хотя бы один | приём оплаты |
| tesseract + rus | опционально | OCR скриншотов для тизера |
| OpenAI-совместимый LLM | опционально | краткое описание тизеров |

## Установка и запуск

### Linux / macOS

```bash
cp .env.example .env
# заполни BOT_TOKEN, ADMIN_IDS, CHANNEL_ID, PUBLIC_BASE_URL, TG_WEBHOOK_SECRET
# и хотя бы один провайдер оплаты
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python -m bot.seed   # создать тарифы по умолчанию
./start.sh                     # или .venv/bin/python -m bot
```

Можно и через `uv`:

```bash
uv sync
uv run python -m bot.seed
uv run python -m bot
```

### Windows

```bat
start.bat
```

`start.bat` сам создаст venv, поставит зависимости, создаст `.env` из примера и
запустит бота. После первого запуска заполни `.env` и запусти `start.bat` снова.

### Docker

```bash
cp .env.example .env
docker compose up -d --build
docker compose run --rm bot uv run python -m bot.seed
```

Сервис поднимает HTTP на `PORT` (по умолчанию `8080`) и сам ставит Telegram-вебхук:

- `POST /tg/webhook` — Telegram;
- `POST /tribute/webhook` — Tribute;
- `POST /cryptobot/webhook` — CryptoBot;
- `POST /lolz/webhook` — Lolz;
- `POST /xrocket/webhook` — xRocket Pay (`Signature-Version`, `Signature-Timestamp`, `Signature`);
- `GET /payment/success` и `/payment/fail` — возврат после оплаты;
- `GET /health` — healthcheck.

Нужен HTTPS-прокси на `127.0.0.1:8080`. Пример Caddy:

```
bot.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

## Конфигурация

Все ключи и дефолты — в [`.env.example`](.env.example). Основные группы:

| Ключ | Обязателен | Что значит |
|---|---|---|
| `BOT_TOKEN` | да | токен от [@BotFather](https://t.me/BotFather) |
| `BOT_USERNAME` | да | username бота без `@` (для реферальных ссылок и тизера) |
| `ADMIN_IDS` | да | ID админов через запятую |
| `CHANNEL_ID` | да | ID приватного канала, начинается с `-100` |
| `PUBLIC_BASE_URL` | да | публичный HTTPS-адрес сервиса без `/` |
| `TG_WEBHOOK_SECRET` | да | секрет вебхука Telegram, `openssl rand -hex 32` |
| `TRIBUTE_API_KEY` / `TRIBUTE_SHOP_ID` | нет* | Tribute Shop API |
| `XROCKET_TOKEN` / `XROCKET_WEBHOOK_SECRET` | нет* | xRocket Pay API (Bearer JWT) и секрет вебхука |
| `TRIBUTE_SUBSCRIPTION_URL` | нет | публичная Tribute-подписка как отдельный способ оплаты |
| `CRYPTOPAY_TOKEN` | нет* | Crypto Pay / CryptoBot |
| `CRYPTOPAY_RUB_PER_USDT` | нет | курс RUB/USDT для рублёвых тарифов |
| `LOLZ_TOKEN` / `LOLZ_MERCHANT_ID` / `LOLZ_MERCHANT_SECRET` | нет* | Lolz / LZT Market |
| `STARS_ENABLED` | нет* | нативная оплата Telegram Stars (`XTR`) |
| `BITGET_API_KEY` / `_SECRET` / `_PASSPHRASE` | нет | read-only API для проверки крипто-депозитов |
| `PRIVACY_URL` / `TERMS_URL` / `SUPPORT_URL` | нет | ссылки в меню «Документы» и кнопка поддержки |
| `MANUAL_CRYPTO_WALLETS` | нет | JSON `{сеть: адрес}` для ручной крипто-оплаты |
| `TEASER_ENABLED` / `TEASER_CHANNEL_ID` / `TEASER_SOURCE_CHANNEL_ID` | нет | тизер-канал: куда и откуда зеркалить |
| `TEASER_APPROVAL` / `TEASER_OCR_ENABLED` / `HERMES_URL` | нет | подтверждение черновиков, OCR и LLM-сжатие |
| `KEY_OFFER_ENABLED` + `KEY_OFFER_*` | нет | витрина ручного товара («🔑 Купить ключ») |
| `FIRST_PURCHASE_DISCOUNTS` | нет | скидки первой покупки, напр. `quarterly=20,yearly=40` |
| `REVENUE_CHANNEL` / `REVENUE_TRIBUTE_RUB` / `REVENUE_MEMBERS` | нет | ежедневный пост дохода; пустой канал — выключено |
| `GRACE_HOURS`, `INVITE_TTL_HOURS`, `REMINDER_DAYS`, `RECONCILE_MINUTES` | нет | политика доступа и напоминаний |

\* Нужен хотя бы один платёжный провайдер (Tribute, CryptoBot, Lolz, xRocket или Stars).

### Быстрый старт с платежами

1. **Tribute:** создай shop, включи recurring, создай API key в Creator Dashboard →
   Settings → API Keys, укажи webhook `https://bot.example.com/tribute/webhook`.
   Если API key недоступен — используй `TRIBUTE_SUBSCRIPTION_URL`; доступ по нему
   выдаёт Tribute, бот таких пользователей не трогает (`origin='external'`).
   Цены на странице Tribute должны совпадать с тарифами бота.
2. **CryptoBot:** [@CryptoBot](https://t.me/CryptoBot) → Crypto Pay → Create App →
   API Token; webhook `https://bot.example.com/cryptobot/webhook`.
3. **Lolz:** получи invoice-scope токен и merchant-данные; callback
   `https://bot.example.com/lolz/webhook`; `LOLZ_MERCHANT_SECRET` — значение
   заголовка `x-secret-key`, не HMAC.
4. **xRocket Pay:** `XROCKET_TOKEN` (Bearer JWT из кабинета xRocket) и `XROCKET_WEBHOOK_SECRET`; webhook `https://bot.example.com/xrocket/webhook`. Инвойсы в USD/USDT, лимит $1–$1000.
5. **Telegram Stars:** `STARS_ENABLED=true`; для тарифов без `stars_amount`
   работает `STARS_PER_USD` (80 ⭐ за $1) и `STARS_MARKUP_PERCENT`.

### Канал

1. Создай приватный канал и добавь бота админом с правами «Приглашать пользователей»
   и «Блокировать пользователей».
2. Выключи «Участники могут добавлять участников», иначе люди зайдут мимо кассы.
3. ID канала (`-100...`) укажи в `CHANNEL_ID`.

## Как это работает

```
Telegram user
   │  /start → тариф → выбор провайдера
   ▼
Tribute / CryptoBot / Lolz / Stars / Bitget
   │  webhook: shop_order, invoice_paid, Lolz callback
   ▼
Bot ──► SQLite: orders, entitlements, members, invite_links, reviews
   │
   ├─ оплата → join-request ссылка → approve по entitlement
   ├─ chat_member → определяем origin по invite_link.creator
   └─ reconciler → продлить / кикнуть / вернуть, только по своим правилам
```

### Правило владения (ownership)

| Как зашёл | origin | Что делает бот |
|---|---|---|
| join-request по ссылке бота, доступ активен | `bot` | одобряет заявку, управляет доступом |
| join-request по ссылке бота, доступа нет | — | отправляет тарифы и отклоняет заявку |
| по старой персональной ссылке бота, правильный user | `bot` | управляет: кикает по истечении |
| по старой ссылке бота, другой user | — | отзывает ссылку; кикает только если нет активного доступа |
| Tribute-бот или админ | `external` | не трогает вообще |
| ссылки нет / неизвестна | `unknown` | не трогает, пишет админу |

Кик выполняется только при `origin='bot'` и `now > ends_at + GRACE_HOURS`, один раз,
с проверкой агрегированного `MAX(ends_at)` по всем активным entitlements.

### Тизер-канал и маскировка

Тизер получает только обезличенные превью: email, URL, телефоны, токены, карты и
упоминания вырезаются, многострочные посты сохраняют структуру, короткий трёп без
ключей отбрасывается. По умолчанию черновик уходит админам на подтверждение
(`TEASER_APPROVAL=true`). Бот должен быть админом в источнике и в целевом канале;
для форумной супергруппы в BotFather выключи privacy mode.

### Тарифы и скидки

`period` — период списания Tribute: `onetime`, `weekly`, `monthly`, `quarterly`,
`halfyearly`, `yearly`. Для `onetime` доступ выдаётся на `days` дней; остальные —
рекуррент Tribute, бот берёт `memberExpiresAt` из вебхука. CryptoBot и Lolz всегда
разовые, независимо от `period`.

Тарифы по умолчанию (`python -m bot.seed`): 1 месяц — 499 ₽, 3 месяца — 999 ₽,
12 месяцев — 1 989 ₽. Скидки первой покупки задаются процентами в
`FIRST_PURCHASE_DISCOUNTS`, поэтому автоматически применяются к новым ценам.
Промокоды создаются в админке (`/addpromo`) и бывают трёх типов: `days`, `discount`,
`fixed`.

## Команды

Пользователь:

- `/start` — меню и покупка;
- `/my` — статус подписки, ссылка в канал и управление продлением;
- `/cancel` — отключить автопродление с сохранением оплаченного периода;
- `/resume` — возобновить автопродление без потери оплаченного срока;
- `/ref` — реферальная ссылка и статистика;
- `/promo` — ввести промокод;
- `/reviews` — отзывы;
- `/docs` — политика, соглашение и поддержка;
- `/lang` — переключить язык (RU/EN).

Админ:

- `/admin` — админ-панель, статистика и переключатели;
- `/stats`, `/plans`, `/providers`, `/members`, `/revenue`, `/revenue_post`;
- `/addplan КОД ДНЕЙ ПЕРИОД ЦЕНА НАЗВАНИЕ`, `/delplan КОД`, `/stars КОД КОЛИЧЕСТВО`;
- `/grant USER_ID ДНЕЙ`, `/revoke USER_ID`, `/check USER_ID`, `/sync`,
  `/kick_expired`;
- `/addpromo КОД days|discount|fixed ЗНАЧЕНИЕ [ЛИМИТ]`, `/delpromo КОД`, `/promos`;
- `/addkey`, `/editkey`, `/keys`, `/delkey` — витрина ручных товаров;
- `/premiumemoji on|off`, `/premiumpack 1|2`;
- `/teaser on|off`, `/teaser_llm on|off`, `/teaser_balance СУММА`,
  `/teaser_digest`, `/teaser_test key|abuse`, `/ingest` (ответом на пост);
- `/cancel_order UUID`, `/tribute`, `/editmode`, `/whoami`, `/id`.

Примеры тарифов:

```
/addplan monthly 30 monthly 499 1 месяц
/addplan quarterly 90 quarterly 999 3 месяца
/addplan yearly 365 yearly 1989 12 месяцев
/stars monthly 150
```

Цена указывается в основных единицах валюты (`499` = 499 ₽), в Tribute API уходит
в копейках. Stars работают только для `onetime` и `monthly`.

## Тесты

```bash
uv run pytest
uv run ruff check .
```

## Структура

```
bot/
  config.py          env + валидация
  db.py              SQLite, WAL, схема и миграции
  domain.py          подписи, entitlement-математика, ownership
  repo.py            SQL-операции
  reviews.py         проверка покупок/участия для отзывов
  ui.py              премиум-эмодзи, цветные кнопки, fallback
  assets/emoji/      pack1_mapping.json + pack2_mapping.json
  seed.py            тарифы по умолчанию
  tribute.py         Tribute Shop API client
  providers/         cryptobot, lolz, bitget
  services/          access, payments, crypto, teaser, llm, revenue
  telegram/          aiogram-роутеры, админка, отзывы, тизер
  web.py             aiohttp: вебхуки, health, reconciler
tests/               pytest-тесты
```

## Известные ограничения

- Бот не может добавить пользователя в канал сам — он одобряет join request или
  выдаёт ссылку.
- Join-request ссылка постоянная: пересланная ссылка не даёт доступ, потому что бот
  одобряет заявку только при активной подписке.
- Старые персональные ссылки (`member_limit=1`) остаются рабочими, но новые выдаются
  как join-request.
- Тизар и OCR требуют установленного `tesseract`; без него скриншоты пропускаются.
- Внешняя Tribute-подписка (`TRIBUTE_SUBSCRIPTION_URL`) имеет свои цены на стороне
  Tribute — их нужно синхронизировать вручную.
- Кик по сроку срабатывает только для `origin='bot'`; участников, которых добавил
  Tribute или админ, бот не удаляет.
- Если Tribute уже управляет каналом, бот не трогает Tribute-подписчиков; при
  повторной покупке сработает сценарий возврата по ссылке.

## Частые проблемы

| Симптом | Причина | Что делать |
|---|---|---|
| Не приходят вебхуки | нет HTTPS или неверный `PUBLIC_BASE_URL` | проверь прокси и URL вебхуков в кабинетах провайдеров |
| `TRIBUTE_API_KEY` пуст | не выбран ни один провайдер | заполни хотя бы один из Tribute/CryptoBot/Lolz/Stars |
| Не создаётся ссылка в канал | бот не админ или нет прав | выдай `can_invite_users` и `can_restrict_members` |
| Люди заходят без оплаты | включены приглашения участниками | выключи «Участники могут добавлять участников» |
| Нет цены в CryptoBot для RUB | не задан `CRYPTOPAY_RUB_PER_USDT` | укажи курс RUB за 1 USDT |
| Не работает тизер | бот не админ в источнике/цели или включён privacy mode | добавь бота админом, выключи privacy mode |

## Лицензия

См. [LICENSE](LICENSE) — MIT + условие добросовестного использования
(без обмана людей и без абуза сервисов). Дополнительно — [DISCLAIMER.md](DISCLAIMER.md).

---

🔥 Telegram: [@antivibedrake](https://t.me/antivibedrake) · [@zakurulife](https://t.me/zakurulife)
