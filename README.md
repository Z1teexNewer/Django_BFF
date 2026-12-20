# P2P Wallet BFF (Django)

Веб-интерфейс и BFF-слой (Backend for Frontend) на Django для финансового ядра transaction_service (Go + PostgreSQL).

Архитектурная граница: Go-сервис владеет таблицей `users`, аутентификацией, выпуском/проверкой JWT, счетами, балансами и журналом проводок. Django не хранит пароли, балансы и историю транзакций — работает как HTTP-клиент к Go API, управляет серверными сессиями, конвертирует денежные суммы, управляет жизненным циклом `Idempotency-Key` и хранит локальную записную книжку получателей (`SavedContact`).

## Ключевые решения и безопасность

- **Серверные сессии без `django.contrib.auth`:** `access_token`, `user_id` и `email` хранятся в серверной БД-сессии (`django_session`, `SESSION_COOKIE_AGE = 86400`), в браузер передаётся только `HttpOnly` cookie `sessionid`. При входе/регистрации выполняется `session.cycle_key()`, при выходе (`POST /logout/`) и при `401` от Go — `session.flush()`.
- **Защита кэша, CSRF и секретов:** на auth-страницах и всех защищённых `@jwt_required` view выставляется `@never_cache` (`Cache-Control: no-store`); на `login_view` и `register_view` — `@sensitive_post_parameters(...)`; все мутирующие действия работают только по `POST` с CSRF-токеном; параметр `?next=` проверяется через `url_has_allowed_host_and_scheme`; `GoLedgerClient` не логирует заголовки `Authorization`, `X-Admin-Key` и тела auth-запросов.
- **Точная работа с деньгами:** ввод сумм через `DecimalField` (до 2 знаков после запятой), конвертация в `int64` минорных единиц (`decimal_to_minor`) внутри форм без использования `float`.
- **Жизненный цикл `Idempotency-Key`:** скрытое поле `UUIDField` в формах перевода и пополнения (отсекает не-ASCII/невалидные значения до `httpx`). При транзиентной ошибке (таймаут, `500`, `503`, `409 IDEMPOTENCY_IN_PROGRESS`) ключ сохраняется в форме для безопасного повтора; при бизнес-ошибке (`INSUFFICIENT_FUNDS`, `CURRENCY_MISMATCH`, `ACCOUNT_NOT_ACTIVE`) ключ ротируется на новый UUID, чтобы правка полей не вызывала `409 IDEMPOTENCY_CONFLICT`.
- **Защита от IDOR и атомарность контактов:** все запросы к `SavedContact` фильтруются по `owner_user_id` из сессии; создание контакта обёрнуто в `transaction.atomic()` для безопасной обработки `IntegrityError` при дубле `(owner_user_id, account_id)`.
- **Демо-пополнение:** управляется флагом `ENABLE_DEMO_DEPOSITS` и лимитом `100000.00` за операцию; заголовок `X-Admin-Key` подставляется только на сервере из `GO_ADMIN_API_KEY`.

## Структура проекта

```text
.
├── config/
│   ├── settings.py                  # Загрузка .env, настройки сессий, cookie, Go API и флагов
│   ├── urls.py                      # Корневой роутинг
│   └── wsgi.py
├── wallet/
│   ├── clients/
│   │   ├── go_ledger.py             # GoLedgerClient (httpx), исключения, маппинг кодов ошибок
│   │   └── money.py                 # Конвертация Decimal <-> int64 (minor units) и форматирование
│   ├── views/
│   │   ├── auth.py                  # /register/, /login/, /logout/
│   │   ├── accounts.py              # /, /accounts/create/, /deposits/, /accounts/<uuid>/transactions/
│   │   ├── transfers.py             # /transfer/
│   │   └── contacts.py              # /contacts/, /contacts/<id>/delete/
│   ├── models.py                    # SavedContact (SQLite)
│   ├── forms.py                     # Формы с валидацией UTF-8 пароля, minor units и UUID Idempotency-Key
│   ├── decorators.py                # jwt_required (@never_cache, 401 -> flush, GoTransientError -> 503)
│   ├── services.py                  # Сборка контекста дашборда, квитанции, разбор дат
│   ├── urls.py                      # Маршруты приложения
│   ├── templatetags/
│   │   └── money_tags.py            # Фильтры format_amount, format_signed_amount, short_uuid
│   ├── templates/wallet/            # Django Templates (PicoCSS CDN)
│   └── tests/
│       ├── test_money.py            # Тесты конвертации и форматирования сумм
│       ├── test_go_client.py        # Тесты GoLedgerClient на httpx.MockTransport
│       ├── test_auth.py             # Тесты регистрации, логина, сессий, 401 и Open Redirect
│       ├── test_accounts.py         # Тесты дашборда, счетов, депозитов и keyset-истории
│       └── test_transfers_and_contacts.py # Тесты переводов, Idempotency-Key и IDOR в контактах
├── manage.py
├── requirements.txt
├── .env.example
└── django_bff_plan.md
```

## Локальный запуск

Требования: Python 3.12+ и запущенный Go-сервис `transaction_service` (по умолчанию на `http://127.0.0.1:8080`).

1. Создать виртуальное окружение и установить зависимости:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

2. Скопировать шаблон переменных окружения и заполнить значения:

```powershell
Copy-Item .env.example .env
```

Переменные окружения:
- `DJANGO_SECRET_KEY` — секретный ключ Django (обязателен при `DJANGO_DEBUG=false`).
- `DJANGO_DEBUG` — `true` / `false` (по умолчанию `false`).
- `DJANGO_ALLOWED_HOSTS` — список хостов через запятую (по умолчанию `127.0.0.1,localhost`).
- `DJANGO_SECURE_COOKIES` — `false` локально на HTTP, `true` под HTTPS.
- `GO_API_BASE_URL` — базовый URL Go-сервиса (по умолчанию `http://127.0.0.1:8080`).
- `GO_ADMIN_API_KEY` — внутренний ключ для `POST /api/v1/deposits` (должен совпадать с `ADMIN_API_KEY` в Go).
- `ENABLE_DEMO_DEPOSITS` — `true` / `false` (по умолчанию `false`).

3. Применить миграции SQLite (`sessions`, `wallet`):

```powershell
.\.venv\Scripts\python.exe manage.py migrate
```

4. Запустить сервер разработки на порту `8000`:

```powershell
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

## Маршруты

| Метод | URL | Назначение |
|---|---|---|
| `GET`, `POST` | `/register/` | Регистрация пользователя в Go (`POST /api/v1/auth/register`) |
| `GET`, `POST` | `/login/` | Вход (`POST /api/v1/auth/login`), сохранение JWT в сессии |
| `POST` | `/logout/` | Очистка серверной сессии (`session.flush()`) |
| `GET` | `/` | Дашборд: список счетов (`GET /api/v1/accounts`), открытие счёта, демо-пополнение |
| `POST` | `/accounts/create/` | Создание счёта (`POST /api/v1/accounts`, лимит 10 незакрытых счетов) |
| `POST` | `/deposits/` | Демо-пополнение (`POST /api/v1/deposits` с `X-Admin-Key` и `Idempotency-Key`) |
| `GET`, `POST` | `/transfer/` | Перевод (`POST /api/v1/transfers`) с выбором из контактов и PRG-квитанцией |
| `GET` | `/accounts/<uuid>/transactions/` | История проводок с keyset-пагинацией (`?cursor=...`) |
| `GET`, `POST` | `/contacts/` | Просмотр и добавление сохранённых получателей (`SavedContact`) |
| `POST` | `/contacts/<id>/delete/` | Удаление контакта текущего пользователя |

## Тестирование

Запуск unit-тестов (38 тестов, Go API мокируется через `httpx.MockTransport` и `unittest.mock`):

```powershell
.\.venv\Scripts\python.exe manage.py test -v 2
```

### Ручная сквозная проверка с Go-сервисом

1. Запустить PostgreSQL и Go-сервис (`transaction_service`) на `:8080`.
2. Убедиться, что `GO_ADMIN_API_KEY` в `.env` Django совпадает с `ADMIN_API_KEY` в `.env` Go.
3. Запустить Django на `http://127.0.0.1:8000`.
4. Проверить сценарий:
   - зарегистрировать двух пользователей (например, в обычном окне и в режиме инкогнито);
   - открыть по счёту `RUB` у каждого, скопировать UUID счёта второго пользователя;
   - пополнить счёт первого пользователя через блок «Пополнить счёт (Демо)»;
   - добавить счёт второго пользователя в «Контакты» у первого;
   - выполнить перевод на `/transfer/`, проверить квитанцию и обновлённые балансы;
   - открыть «История» у обоих счетов и проверить парные проводки (`-amount` и `+amount`) и пагинацию.
