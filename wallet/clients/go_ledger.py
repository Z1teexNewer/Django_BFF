import logging
from typing import Any

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

ERROR_MESSAGES: dict[str, str] = {
    "VALIDATION_ERROR": "Проверьте корректность заполненных полей.",
    "INVALID_INPUT": "Переданы некорректные данные.",
    "INVALID_AMOUNT": "Сумма должна быть больше нуля.",
    "SAME_ACCOUNT": "Счёт списания и счёт зачисления должны отличаться.",
    "CURRENCY_MISMATCH": "Валюты счёта отправителя и получателя не совпадают.",
    "AMOUNT_OVERFLOW": "Сумма превышает максимально допустимый баланс.",
    "UNAUTHORIZED": "Сессия истекла. Войдите снова.",
    "INVALID_CREDENTIALS": "Неверный email или пароль.",
    "FORBIDDEN": "Недостаточно прав для выполнения этой операции.",
    "ACCOUNT_NOT_FOUND": "Счёт не найден.",
    "USER_NOT_FOUND": "Пользователь не найден.",
    "EMAIL_ALREADY_EXISTS": "Пользователь с таким email уже зарегистрирован.",
    "ACCOUNT_NOT_ACTIVE": "Один из счетов не активен (заморожен или закрыт).",
    "ACCOUNT_LIMIT_REACHED": "Достигнут лимит активных счетов (не более 10).",
    "INSUFFICIENT_FUNDS": "Недостаточно средств на счёте.",
    "IDEMPOTENCY_CONFLICT": "Ключ операции уже использован с другими параметрами. Попробуйте отправить форму заново.",
    "IDEMPOTENCY_IN_PROGRESS": "Операция ещё обрабатывается. Повторите отправку через пару секунд.",
    "REQUEST_TOO_LARGE": "Слишком большой объём переданных данных.",
    "DEADLOCK_RETRY_EXHAUSTED": "Временный конфликт транзакций. Нажмите «Отправить» ещё раз — повтор безопасен.",
    "SERVICE_UNAVAILABLE": "Платёжный сервис временно недоступен. Попробуйте позже.",
    "INTERNAL_ERROR": "Внутренняя ошибка платёжного сервиса. Повторите попытку позже.",
}

TRANSIENT_ERROR_CODES = frozenset({
    "IDEMPOTENCY_IN_PROGRESS",
    "DEADLOCK_RETRY_EXHAUSTED",
    "SERVICE_UNAVAILABLE",
    "INTERNAL_ERROR",
})


class GoLedgerError(Exception):
    """Base error raised when Go Transaction Service returns an error or fails."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int | None = None,
        user_message: str | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        self.user_message = user_message or ERROR_MESSAGES.get(
            code, "Не удалось выполнить операцию. Попробуйте позже."
        )
        super().__init__(f"{code}: {message}")


class GoAuthError(GoLedgerError):
    """Raised on 401 responses (invalid credentials or expired/invalid JWT)."""


class GoBusinessError(GoLedgerError):
    """Raised on deterministic 4xx business/validation errors."""


class GoTransientError(GoLedgerError):
    """Raised on transient errors where retrying with the same Idempotency-Key is safe."""


class GoUnavailableError(GoTransientError):
    """Raised when Go service cannot be reached or returns 503 SERVICE_UNAVAILABLE."""


def _normalize_description(description: str | None) -> str | None:
    if description is None:
        return None
    stripped = description.strip()
    return stripped if stripped else None


class GoLedgerClient:
    """Synchronous HTTP client for Go Transaction Service API v1."""

    def __init__(
        self,
        base_url: str,
        admin_api_key: str = "",
        connect_timeout: float = 3.0,
        read_timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._admin_api_key = admin_api_key
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=read_timeout,
                write=read_timeout,
                pool=connect_timeout,
            ),
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "GoLedgerClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def register(self, username: str, email: str, password: str) -> dict[str, Any]:
        data = self._request(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "username": username.strip(),
                "email": email.strip(),
                "password": password,
            },
        )
        return self._validate_auth_payload(data, "/api/v1/auth/register")

    def login(self, email: str, password: str) -> dict[str, Any]:
        data = self._request(
            "POST",
            "/api/v1/auth/login",
            json_body={
                "email": email.strip(),
                "password": password,
            },
        )
        return self._validate_auth_payload(data, "/api/v1/auth/login")

    @staticmethod
    def _validate_auth_payload(data: dict[str, Any], path: str) -> dict[str, Any]:
        user_id = data.get("user_id")
        access_token = data.get("access_token")
        if (
            not isinstance(user_id, str)
            or not user_id.strip()
            or not isinstance(access_token, str)
            or not access_token.strip()
        ):
            logger.error("Go API incomplete auth payload: path=%s", path)
            raise GoTransientError(
                code="INTERNAL_ERROR",
                message="incomplete auth payload from Go API",
            )
        return {"user_id": user_id.strip(), "access_token": access_token.strip()}

    def create_account(self, access_token: str, currency: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/accounts",
            access_token=access_token,
            json_body={"currency": currency.strip().upper()},
        )

    def list_accounts(self, access_token: str) -> list[dict[str, Any]]:
        data = self._request(
            "GET",
            "/api/v1/accounts",
            access_token=access_token,
        )
        accounts = data.get("accounts")
        return accounts if isinstance(accounts, list) else []

    def list_account_transactions(
        self,
        access_token: str,
        account_id: str,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if cursor and cursor.strip():
            params["cursor"] = cursor.strip()
        return self._request(
            "GET",
            f"/api/v1/accounts/{account_id}/transactions",
            access_token=access_token,
            params=params,
        )

    def deposit(
        self,
        access_token: str,
        account_id: str,
        amount: int,
        idempotency_key: str,
        description: str | None = None,
    ) -> dict[str, Any]:
        if not self._admin_api_key:
            raise GoUnavailableError(
                code="ADMIN_KEY_NOT_CONFIGURED",
                message="GO_ADMIN_API_KEY is not configured",
                user_message="Демо-пополнение не настроено на сервере.",
            )

        body: dict[str, Any] = {
            "account_id": account_id,
            "amount": amount,
        }
        normalized_desc = _normalize_description(description)
        if normalized_desc is not None:
            body["description"] = normalized_desc

        return self._request(
            "POST",
            "/api/v1/deposits",
            access_token=access_token,
            extra_headers={
                "X-Admin-Key": self._admin_api_key,
                "Idempotency-Key": idempotency_key,
            },
            json_body=body,
        )

    def transfer(
        self,
        access_token: str,
        from_account_id: str,
        to_account_id: str,
        amount: int,
        idempotency_key: str,
        description: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "from_account_id": from_account_id,
            "to_account_id": to_account_id,
            "amount": amount,
        }
        normalized_desc = _normalize_description(description)
        if normalized_desc is not None:
            body["description"] = normalized_desc

        return self._request(
            "POST",
            "/api/v1/transfers",
            access_token=access_token,
            extra_headers={"Idempotency-Key": idempotency_key},
            json_body=body,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        extra_headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"
        if extra_headers:
            headers.update(extra_headers)

        try:
            response = self._client.request(
                method=method,
                url=path,
                headers=headers,
                params=params,
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            logger.warning("Go API timeout: method=%s path=%s", method, path)
            raise GoTransientError(
                code="TIMEOUT",
                message="Go API request timed out",
                user_message=(
                    "Платёжный сервис не ответил вовремя. "
                    "Повторите отправку — при наличии ключа операции двойного списания не будет."
                ),
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("Go API network error: method=%s path=%s", method, path)
            raise GoUnavailableError(
                code="SERVICE_UNAVAILABLE",
                message="Go API connection error",
            ) from exc

        if 200 <= response.status_code < 300:
            try:
                payload = response.json()
            except ValueError as exc:
                logger.error(
                    "Go API invalid JSON response: method=%s path=%s status=%d",
                    method,
                    path,
                    response.status_code,
                )
                raise GoTransientError(
                    code="INTERNAL_ERROR",
                    message="invalid JSON response from Go API",
                    status_code=response.status_code,
                ) from exc
            return payload if isinstance(payload, dict) else {}

        self._raise_for_error_response(method, path, response)
        raise AssertionError("unreachable")

    def _raise_for_error_response(
        self, method: str, path: str, response: httpx.Response
    ) -> None:
        status = response.status_code
        code = "INTERNAL_ERROR" if status >= 500 else "VALIDATION_ERROR"
        message = f"HTTP {status}"

        try:
            payload = response.json()
            if isinstance(payload, dict):
                raw_code = payload.get("code")
                raw_message = payload.get("message")
                if isinstance(raw_code, str) and raw_code.strip():
                    code = raw_code.strip()
                if isinstance(raw_message, str) and raw_message.strip():
                    message = raw_message.strip()
        except ValueError:
            pass

        # Never log headers or request/response bodies to avoid leaking tokens/keys/passwords.
        logger.warning(
            "Go API error: method=%s path=%s status=%d code=%s",
            method,
            path,
            status,
            code,
        )

        if status == 401:
            raise GoAuthError(code=code, message=message, status_code=status)
        if status == 503 and code == "SERVICE_UNAVAILABLE":
            raise GoUnavailableError(code=code, message=message, status_code=status)
        if status >= 500 or code in TRANSIENT_ERROR_CODES:
            raise GoTransientError(code=code, message=message, status_code=status)
        raise GoBusinessError(code=code, message=message, status_code=status)


def get_go_client() -> GoLedgerClient:
    return GoLedgerClient(
        base_url=settings.GO_API_BASE_URL,
        admin_api_key=settings.GO_ADMIN_API_KEY,
        connect_timeout=settings.GO_API_CONNECT_TIMEOUT,
        read_timeout=settings.GO_API_READ_TIMEOUT,
    )
