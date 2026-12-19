# План реализации Django BFF (P2P Wallet)

Архитектурная граница: Go-сервис (`transaction_service`, порт `:8080`) является единственным владельцем таблицы `users`, аутентификации, JWT, счетов, балансов и журнала проводок. Django-сервис (`transaction_service_djangoBFF`, порт `:8000`) выступает как BFF (Backend for Frontend) и HTTP-клиент: рендерит веб-интерфейс, управляет серверными сессиями, конвертирует суммы, управляет `Idempotency-Key` и хранит локальную записную книжку получателей.

---

## 1. Зафиксированные технические решения

### 1.1. Сессии и аутентификация (без `django.contrib.auth`)
* Пользователи и пароли в Django не хранятся.
* После `POST /api/v1/auth/register` или `POST /api/v1/auth/login` в Go Django сохраняет в серверной сессии (`request.session`, backend `django.contrib.sessions.backends.db` на SQLite):
  * `access_token` (JWT от Go);
  * `user_id` (UUID);
  * `email` (для отображения в интерфейсе).
* В браузер передаётся только `HttpOnly` cookie `sessionid`; JWT в HTML, JS и cookies не попадает.
* При входе/регистрации выполняется `request.session.cycle_key()`; при выходе (`POST /logout/`) и при получении `401 UNAUTHORIZED` от Go — `request.session.flush()`.
* Время жизни сессии: `SESSION_COOKIE_AGE = 86400` (согласовано с `JWT_TTL = 24h` в Go).

### 1.2. Локальное хранилище Django (SQLite)
Используется только для `django_session` и одной UX-модели `SavedContact` (без дублирования балансов и истории транзакций):
* `owner_user_id` — `UUIDField(db_index=True)` (внешний идентификатор из Go без `ForeignKey`);
* `name` — `CharField(max_length=100)`;
* `account_id` — `UUIDField`;
* `currency` — `CharField(max_length=3, choices=[("RUB", "RUB"), ("USD", "USD"), ("EUR", "EUR")])`;
* `created_at` — `DateTimeField(auto_now_add=True)`;
* Ограничение уникальности: `UniqueConstraint(fields=["owner_user_id", "account_id"])`.

### 1.3. HTTP-клиент к Go API (`GoLedgerClient`)
* Библиотека: синхронный `httpx.Client` с явными таймаутами (`connect=3.0s`, `read=10.0s`).
* Используемые эндпоинты Go:
  * `GET /health`
  * `POST /api/v1/auth/register`
  * `POST /api/v1/auth/login`
  * `POST /api/v1/accounts` (`Authorization: Bearer <token>`)
  * `GET /api/v1/accounts` (`Authorization: Bearer <token>`)
  * `GET /api/v1/accounts/{id}/transactions?limit=<1..100>&cursor=<base64>` (`Authorization: Bearer <token>`)
  * `POST /api/v1/deposits` (`X-Admin-Key`, `Authorization: Bearer <token>`, `Idempotency-Key`)
  * `POST /api/v1/transfers` (`Authorization: Bearer <token>`, `Idempotency-Key`)
* Маппинг ошибок: клиент парсит `{"code": "...", "message": "..."}` и преобразует `code` в типизированные исключения (`GoAuthError`, `GoBusinessError`, `GoTransientError`, `GoUnavailableError`) и русскоязычные сообщения для UI.
* В JSON не отправляются лишние поля (в Go включён `DisallowUnknownFields`).

### 1.4. Идемпотентность и работа с деньгами
* **Идемпотентность:** при `GET` формы перевода или пополнения генерируется `uuid4` в скрытом поле `idempotency_key`.
  * При сетевой ошибке, таймауте, `500`, `503 DEADLOCK_RETRY_EXHAUSTED` или `409 IDEMPOTENCY_IN_PROGRESS` ключ **сохраняется** в форме для безопасного повтора.
  * При бизнес-ошибке (`400`, `403`, `404`, `409 INSUFFICIENT_FUNDS`, `409 ACCOUNT_NOT_ACTIVE`, `409 CURRENCY_MISMATCH`) при перерисовке формы выдаётся **новый** `idempotency_key`, чтобы изменение суммы/счёта не вызывало `409 IDEMPOTENCY_CONFLICT`.
* **Денежная арифметика:** ввод через `DecimalField(min_value=Decimal("0.01"), max_digits=12, decimal_places=2)`, конвертация в минорные единицы `int((amount * Decimal("100")).quantize(Decimal("1")))` без использования `float`. Обратное форматирование в шаблонах — через `Decimal(value) / Decimal("100")`.
* **Поле `description`:** пустая строка/пробелы нормализуются в `None` и не передаются в JSON (согласовано с вычислением `request_hash` в Go); ограничение длины — 500 символов.

### 1.5. Демо-пополнение (`POST /api/v1/deposits`)
* Управляется флагом `ENABLE_DEMO_DEPOSITS` в `.env` (по умолчанию `true`).
* Ограничение суммы одного пополнения в форме Django: от `0.01` до `100000.00` (`10_000_000` минорных единиц).
* Заголовок `X-Admin-Key` подставляется на сервере из `GO_ADMIN_API_KEY` и не передаётся на клиент.

### 1.6. Маршруты и UI
* Шаблоны: Django Templates + PicoCSS (CDN, без фронтенд-сборки), паттерн Post-Redirect-Get.
* URL-маршруты:
  * `GET/POST /register/` — регистрация;
  * `GET/POST /login/` — вход;
  * `POST /logout/` — выход;
  * `GET /` — дашборд (список счетов, балансы, копирование UUID, форма открытия счёта, блок демо-пополнения);
  * `POST /accounts/create/` — создание счёта (`RUB`/`USD`/`EUR`);
  * `POST /deposits/` — демо-пополнение выбранного счёта;
  * `GET/POST /transfer/` — форма перевода (выбор счёта списания, выбор из `SavedContact` или ручной ввод `to_account_id`, сумма, описание);
  * `GET /accounts/<uuid:account_id>/transactions/` — история проводок с keyset-пагинацией (`?cursor=...`);
  * `GET/POST /contacts/` — список и добавление контактов;
  * `POST /contacts/<int:contact_id>/delete/` — удаление контакта.

---

## 2. Безопасность и граничные случаи (Edge Cases)

1. **Флаги cookies и CSRF:** `SESSION_COOKIE_HTTPONLY = True`, `SESSION_COOKIE_SAMESITE = "Lax"`; `SESSION_COOKIE_SECURE` и `CSRF_COOKIE_SECURE` задаются через `.env` (`False` для локального HTTP). Все изменяющие запросы, включая `/logout/`, работают только по `POST` с `{% csrf_token %}`.
2. **Защита от IDOR в `SavedContact`:** все операции чтения и удаления контакта выполняются строго с фильтром `owner_user_id=request.session["user_id"]`.
3. **Защита от Open Redirect:** параметр `?next=...` при редиректе после `/login/` проверяется через `django.utils.http.url_has_allowed_host_and_scheme`.
4. **Защита секретов в логах:** `GoLedgerClient` не логирует значения заголовков `Authorization`, `X-Admin-Key` и тела запросов `/auth/login`, `/auth/register`.
5. **Истёкший JWT при активной сессии:** декоратор `jwt_required` перехватывает `GoAuthError` (`401 UNAUTHORIZED`), вызывает `request.session.flush()` и перенаправляет на `/login/` с сообщением об истечении сессии.
6. **Длина пароля в байтах (UTF-8):** форма регистрации проверяет `8 <= len(password.encode("utf-8")) <= 72` (учитывает многобайтовые символы кириллицы под лимит `bcrypt` в Go).
7. **Пустое состояние и лимит счетов:** при `0` счетов на дашборде и `/transfer/` выводится подсказка открыть первый счёт; при `10` не закрытых счетах кнопка создания блокируется в UI, а `409 ACCOUNT_LIMIT_REACHED` обрабатывается штатно.
8. **Невалидный курсор истории:** при `400 INVALID_INPUT` на `GET /accounts/{id}/transactions` выводится предупреждение и ссылка на первую страницу без `cursor`.
9. **Недоступность Go API:** при `httpx.ConnectError` / `httpx.TimeoutException` возвращается корректный HTML-ответ с баннером о недоступности платёжного сервиса без необработанного `500`.

---

## 3. Структура проекта и конфигурация

Корневой каталог: `D:\Desktop\Study_pojects\transaction_service_djangoBFF`

```text
transaction_service_djangoBFF/
├── config/
│   ├── settings.py              # Загрузка .env, настройки сессий, cookies, Go API
│   ├── urls.py                  # Корневой роутинг
│   └── wsgi.py
├── wallet/
│   ├── clients/
│   │   ├── go_ledger.py         # GoLedgerClient (httpx), исключения, маппинг кодов ошибок
│   │   └── money.py             # Конвертация Decimal <-> int64 (minor units)
│   ├── models.py                # SavedContact
│   ├── forms.py                 # Формы Auth, CreateAccount, Deposit, Transfer, Contact
│   ├── decorators.py            # jwt_required, перехват 401 и GoUnavailableError
│   ├── views.py                 # Контроллеры всех экранов
│   ├── urls.py                  # Маршруты приложения
│   ├── templatetags/
│   │   └── money_tags.py        # Фильтры форматирования сумм и короткого UUID
│   ├── templates/wallet/        # base.html, login, register, dashboard, transfer, history, contacts
│   └── tests/                   # Unit-тесты клиента, форм, идемпотентности и views (с моком Go)
├── manage.py
├── requirements.txt             # django, httpx, python-dotenv
├── .env.example
├── .gitignore
└── django_bff_plan.md
```

Переменные окружения (`.env`):
* `DJANGO_SECRET_KEY` — секретный ключ Django (обязательная);
* `DJANGO_DEBUG` — `true` / `false` (по умолчанию `true` локально);
* `DJANGO_ALLOWED_HOSTS` — список хостов через запятую (по умолчанию `127.0.0.1,localhost`);
* `DJANGO_SECURE_COOKIES` — `false` локально, `true` под HTTPS;
* `GO_API_BASE_URL` — базовый URL Go-сервиса (по умолчанию `http://127.0.0.1:8080`);
* `GO_ADMIN_API_KEY` — ключ для `X-Admin-Key` (должен совпадать с `ADMIN_API_KEY` в Go);
* `ENABLE_DEMO_DEPOSITS` — `true` / `false` (по умолчанию `true`).

---

## 4. Пошаговый план реализации

### Этап 1. Каркас проекта, конфигурация и HTTP-клиент
1. Создать виртуальное окружение и установить зависимости (`django`, `httpx`, `python-dotenv`), зафиксировать `requirements.txt`, `.env.example`, `.gitignore`.
2. Инициализировать проект `config` и приложение `wallet`, настроить `settings.py` (чтение `.env`, параметры сессий и cookie, `messages`).
3. Реализовать `wallet/clients/money.py` (конвертация `Decimal` ↔ `int` в минорных единицах).
4. Реализовать `wallet/clients/go_ledger.py`: все 8 методов Go API, таймауты, единый разбор `{"code", "message"}`, словарь пользовательских сообщений по кодам ошибок, запрет логирования секретов.

### Этап 2. Модель `SavedContact`, аутентификация и сессии
1. Создать модель `SavedContact` в `wallet/models.py`, сгенерировать и применить миграции (`python manage.py makemigrations`, `python manage.py migrate`).
2. Реализовать декоратор `jwt_required` (проверка токена в сессии, перехват `401` → `session.flush()` + редирект на `/login/` с валидацией `next`, обработка недоступности Go).
3. Реализовать формы и views для `/register/`, `/login/`, `/logout/` (валидация пароля 8–72 байта UTF-8, `cycle_key()`, `flush()`).
4. Создать базовый шаблон `base.html` (навигация, отображение `email`, flash-сообщения, кнопка `POST /logout/`).

### Этап 3. Дашборд, счета, пополнение, переводы, история и контакты
1. Реализовать дашборд (`GET /`): загрузка счетов через `GET /api/v1/accounts`, пустое состояние при 0 счетов, кнопка копирования UUID, форма `POST /accounts/create/` (с учётом лимита 10 счетов), блок демо-пополнения `POST /deposits/` (флаг `ENABLE_DEMO_DEPOSITS`, лимит `100000.00`, `Idempotency-Key`).
2. Реализовать страницу контактов (`GET/POST /contacts/`, `POST /contacts/<id>/delete/`) с жёсткой фильтрацией по `owner_user_id`.
3. Реализовать страницу переводов (`GET/POST /transfer/`): выбор счёта списания, подстановка `to_account_id` из `SavedContact` или ручной ввод, нормализация `description`, жизненный цикл `idempotency_key` (сохранение при сетевых/5xx/`IN_PROGRESS` ошибках, обновление при бизнес-ошибках).
4. Реализовать историю операций (`GET /accounts/<uuid>/transactions/`): отображение знаковых сумм, типов `TRANSFER`/`DEPOSIT`, пагинация по `next_cursor`, обработка битого курсора.

### Этап 4. Тесты и сквозная проверка с Go-сервисом
1. Написать unit-тесты в `wallet/tests/` (с мокированием `httpx` / `GoLedgerClient`):
   * конвертация сумм (`Decimal` ↔ `int64`) и валидация пароля в байтах UTF-8;
   * маппинг кодов ошибок Go и обработка `401` (сброс сессии);
   * сохранение и обновление `idempotency_key` при транзиентных и бизнес-ошибках;
   * защита от IDOR в `SavedContact` и проверка `ENABLE_DEMO_DEPOSITS`.
2. Запустить тесты: `python manage.py test`.
3. Провести сквозную проверку при запущенных Go (`:8080`) и Django (`:8000`): регистрация → создание счёта → демо-пополнение → добавление контакта → перевод → проверка истории и пагинации → повторный клик по форме (идемпотентность).

