import json

import httpx
from django.test import SimpleTestCase

from wallet.clients import (
    GoAuthError,
    GoBusinessError,
    GoLedgerClient,
    GoTransientError,
    GoUnavailableError,
)


def _build_client(handler, admin_api_key: str = "test-admin-key-32-bytes-minimum-1234") -> GoLedgerClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="http://go.test", transport=transport)
    return GoLedgerClient(
        base_url="http://go.test",
        admin_api_key=admin_api_key,
        client=http_client,
    )


class GoLedgerClientTests(SimpleTestCase):
    def test_register_and_login_validate_auth_payload(self):
        def ok_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(201, json={"user_id": "u-1", "access_token": "tok-1"})

        client = _build_client(ok_handler)
        res = client.register("ivan", "ivan@example.com", "secret123")
        self.assertEqual(res, {"user_id": "u-1", "access_token": "tok-1"})

        def incomplete_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"user_id": "u-1"})

        client_bad = _build_client(incomplete_handler)
        with self.assertRaises(GoTransientError) as ctx:
            client_bad.login("ivan@example.com", "secret123")
        self.assertEqual(ctx.exception.code, "INTERNAL_ERROR")

    def test_error_status_mapping(self):
        cases = [
            (401, "UNAUTHORIZED", GoAuthError),
            (401, "INVALID_CREDENTIALS", GoAuthError),
            (400, "SAME_ACCOUNT", GoBusinessError),
            (403, "FORBIDDEN", GoBusinessError),
            (404, "ACCOUNT_NOT_FOUND", GoBusinessError),
            (409, "INSUFFICIENT_FUNDS", GoBusinessError),
            (409, "IDEMPOTENCY_IN_PROGRESS", GoTransientError),
            (503, "DEADLOCK_RETRY_EXHAUSTED", GoTransientError),
            (500, "INTERNAL_ERROR", GoTransientError),
            (503, "SERVICE_UNAVAILABLE", GoUnavailableError),
        ]
        for status_code, code, exc_cls in cases:
            with self.subTest(status_code=status_code, code=code):
                client = _build_client(
                    lambda req, sc=status_code, c=code: httpx.Response(
                        sc, json={"code": c, "message": "err"}
                    )
                )
                with self.assertRaises(exc_cls) as ctx:
                    client.list_accounts("jwt-token")
                self.assertEqual(ctx.exception.code, code)
                self.assertEqual(ctx.exception.status_code, status_code)

    def test_timeout_raises_transient_and_connect_error_raises_unavailable(self):
        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        with self.assertRaises(GoTransientError):
            _build_client(timeout_handler).list_accounts("jwt-token")

        def connect_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        with self.assertRaises(GoUnavailableError):
            _build_client(connect_handler).list_accounts("jwt-token")

    def test_transfer_omits_blank_description_and_sends_headers(self):
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["auth"] = request.headers.get("Authorization")
            captured["idem"] = request.headers.get("Idempotency-Key")
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(201, json={"transaction_id": "tx-1", "status": "COMPLETED"})

        client = _build_client(handler)
        client.transfer(
            access_token="my-jwt",
            from_account_id="acc-1",
            to_account_id="acc-2",
            amount=1500,
            idempotency_key="11111111-1111-1111-1111-111111111111",
            description="   ",
        )

        self.assertEqual(captured["auth"], "Bearer my-jwt")
        self.assertEqual(captured["idem"], "11111111-1111-1111-1111-111111111111")
        self.assertNotIn("description", captured["body"])
        self.assertEqual(captured["body"]["amount"], 1500)

    def test_deposit_requires_admin_key_and_sends_headers(self):
        client_no_key = _build_client(lambda req: httpx.Response(201, json={}), admin_api_key="")
        with self.assertRaises(GoUnavailableError):
            client_no_key.deposit(
                access_token="jwt",
                account_id="acc-1",
                amount=1000,
                idempotency_key="11111111-1111-1111-1111-111111111111",
            )

        captured: dict = {}

        def ok_handler(request: httpx.Request) -> httpx.Response:
            captured["admin"] = request.headers.get("X-Admin-Key")
            captured["auth"] = request.headers.get("Authorization")
            captured["idem"] = request.headers.get("Idempotency-Key")
            return httpx.Response(201, json={"transaction_id": "tx-dep", "status": "COMPLETED"})

        client = _build_client(ok_handler, admin_api_key="super-secret-admin-key")
        client.deposit(
            access_token="jwt-1",
            account_id="acc-1",
            amount=5000,
            idempotency_key="22222222-2222-2222-2222-222222222222",
            description="Topup",
        )
        self.assertEqual(captured["admin"], "super-secret-admin-key")
        self.assertEqual(captured["auth"], "Bearer jwt-1")
        self.assertEqual(captured["idem"], "22222222-2222-2222-2222-222222222222")
