import base64
import json
import time
import uuid
from unittest.mock import MagicMock, patch

from django.test import TestCase
from django.urls import reverse

from wallet.clients import GoAuthError, GoBusinessError, GoTransientError
from wallet.decorators import (
    SESSION_ACCESS_TOKEN,
    SESSION_EMAIL,
    SESSION_TOKEN_EXP,
    SESSION_USER_ID,
    extract_jwt_exp,
)
from wallet.forms import RegisterForm


def _make_jwt(exp: int | float | bool | None = None) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode()
    payload_dict: dict = {"sub": str(uuid.uuid4())}
    if exp is not None:
        payload_dict["exp"] = exp
    payload = (
        base64.urlsafe_b64encode(json.dumps(payload_dict).encode("utf-8"))
        .rstrip(b"=")
        .decode()
    )
    return f"{header}.{payload}.signature"


def _mock_client_cm(**method_returns):
    mock_client = MagicMock()
    for name, value in method_returns.items():
        if isinstance(value, Exception) or (isinstance(value, type) and issubclass(value, Exception)):
            getattr(mock_client, name).side_effect = value
        else:
            getattr(mock_client, name).return_value = value
    cm = MagicMock()
    cm.__enter__.return_value = mock_client
    cm.__exit__.return_value = None
    return cm, mock_client


class RegisterFormTests(TestCase):
    def test_password_utf8_byte_length_validation(self):
        # 40 Cyrillic chars = 80 UTF-8 bytes (> 72 byte bcrypt limit)
        too_long = RegisterForm({
            "username": "ivan",
            "email": "ivan@example.com",
            "password": "а" * 40,
            "password_confirm": "а" * 40,
        })
        self.assertFalse(too_long.is_valid())
        self.assertIn("password", too_long.errors)

        # 36 Cyrillic chars = 72 UTF-8 bytes (exact upper bound)
        exact_max = RegisterForm({
            "username": "ivan",
            "email": "ivan@example.com",
            "password": "а" * 36,
            "password_confirm": "а" * 36,
        })
        self.assertTrue(exact_max.is_valid())

        # 7 ASCII chars = 7 bytes (< 8)
        too_short = RegisterForm({
            "username": "ivan",
            "email": "ivan@example.com",
            "password": "a" * 7,
            "password_confirm": "a" * 7,
        })
        self.assertFalse(too_short.is_valid())
        self.assertIn("password", too_short.errors)

    def test_password_mismatch_rejected(self):
        form = RegisterForm({
            "username": "ivan",
            "email": "ivan@example.com",
            "password": "password123",
            "password_confirm": "password456",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("password_confirm", form.errors)


class AuthAndSessionViewsTests(TestCase):
    def test_login_and_register_get_have_no_store_cache_control(self):
        for url_name in ("wallet:login", "wallet:register"):
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            self.assertIn("no-store", resp.headers.get("Cache-Control", ""))

    @patch("wallet.views.auth.get_go_client")
    def test_register_success_sets_session_and_cycles_key(self, mock_get_client):
        user_id = str(uuid.uuid4())
        exp = int(time.time()) + 3600
        jwt_token = _make_jwt(exp=exp)
        cm, _ = _mock_client_cm(register={"user_id": user_id, "access_token": jwt_token})
        mock_get_client.return_value = cm

        # Create initial anonymous session before registration
        self.client.get(reverse("wallet:register"))
        session = self.client.session
        session["probe"] = "1"
        session.save()
        old_key = session.session_key

        resp = self.client.post(
            reverse("wallet:register"),
            {
                "username": "ivan",
                "email": "Ivan@Example.com",
                "password": "password123",
                "password_confirm": "password123",
            },
        )
        self.assertRedirects(resp, reverse("wallet:dashboard"), fetch_redirect_response=False)
        self.assertNotEqual(self.client.session.session_key, old_key)
        self.assertEqual(self.client.session[SESSION_USER_ID], user_id)
        self.assertEqual(self.client.session[SESSION_ACCESS_TOKEN], jwt_token)
        self.assertEqual(self.client.session[SESSION_EMAIL], "ivan@example.com")
        self.assertEqual(self.client.session[SESSION_TOKEN_EXP], float(exp))

    @patch("wallet.views.auth.get_go_client")
    def test_register_email_conflict_shows_error(self, mock_get_client):
        cm, _ = _mock_client_cm(
            register=GoBusinessError("EMAIL_ALREADY_EXISTS", "exists", status_code=409)
        )
        mock_get_client.return_value = cm

        resp = self.client.post(
            reverse("wallet:register"),
            {
                "username": "ivan",
                "email": "ivan@example.com",
                "password": "password123",
                "password_confirm": "password123",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "уже зарегистрирован")

    @patch("wallet.views.auth.get_go_client")
    def test_login_respects_safe_next_and_blocks_open_redirect(self, mock_get_client):
        user_id = str(uuid.uuid4())
        cm, _ = _mock_client_cm(
            login={"user_id": user_id, "access_token": _make_jwt(exp=int(time.time()) + 3600)}
        )
        mock_get_client.return_value = cm

        # Unsafe external next must not be echoed into hidden input
        get_resp = self.client.get(reverse("wallet:login") + "?next=https://evil.example/phish")
        self.assertEqual(get_resp.status_code, 200)
        self.assertNotContains(get_resp, "evil.example")

        # Unsafe external next on POST falls back to dashboard
        post_resp = self.client.post(
            reverse("wallet:login"),
            {
                "email": "ivan@example.com",
                "password": "password123",
                "next": "https://evil.example/phish",
            },
        )
        self.assertRedirects(post_resp, reverse("wallet:dashboard"), fetch_redirect_response=False)

        # Logout and test safe internal next
        self.client.post(reverse("wallet:logout"))
        post_safe = self.client.post(
            reverse("wallet:login"),
            {
                "email": "ivan@example.com",
                "password": "password123",
                "next": reverse("wallet:transfer"),
            },
        )
        self.assertRedirects(post_safe, reverse("wallet:transfer"), fetch_redirect_response=False)

    def test_logout_requires_post_and_flushes_session(self):
        session = self.client.session
        session[SESSION_USER_ID] = str(uuid.uuid4())
        session[SESSION_ACCESS_TOKEN] = "jwt-1"
        session.save()

        get_resp = self.client.get(reverse("wallet:logout"))
        self.assertEqual(get_resp.status_code, 405)

        post_resp = self.client.post(reverse("wallet:logout"))
        self.assertRedirects(post_resp, reverse("wallet:login"), fetch_redirect_response=False)
        self.assertNotIn(SESSION_ACCESS_TOKEN, self.client.session)

    def test_jwt_required_redirects_unauthenticated_user(self):
        resp = self.client.get(reverse("wallet:dashboard"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], f"{reverse('wallet:login')}?next=/")

    @patch("wallet.views.accounts.get_go_client")
    def test_jwt_required_flushes_session_on_401(self, mock_get_client):
        session = self.client.session
        session[SESSION_USER_ID] = str(uuid.uuid4())
        session[SESSION_ACCESS_TOKEN] = _make_jwt(exp=int(time.time()) + 3600)
        session[SESSION_TOKEN_EXP] = time.time() + 3600
        session[SESSION_EMAIL] = "ivan@example.com"
        session.save()

        cm, _ = _mock_client_cm(
            list_accounts=GoAuthError("UNAUTHORIZED", "expired", status_code=401)
        )
        mock_get_client.return_value = cm

        resp = self.client.get(reverse("wallet:dashboard"))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp["Location"].startswith(reverse("wallet:login")))
        self.assertNotIn(SESSION_ACCESS_TOKEN, self.client.session)

    @patch("wallet.views.accounts.get_go_client")
    def test_jwt_required_renders_503_on_transient_timeout(self, mock_get_client):
        session = self.client.session
        session[SESSION_USER_ID] = str(uuid.uuid4())
        session[SESSION_ACCESS_TOKEN] = _make_jwt(exp=int(time.time()) + 3600)
        session[SESSION_TOKEN_EXP] = time.time() + 3600
        session.save()

        cm, _ = _mock_client_cm(
            list_accounts=GoTransientError("TIMEOUT", "timed out")
        )
        mock_get_client.return_value = cm

        resp = self.client.get(reverse("wallet:dashboard"))
        self.assertEqual(resp.status_code, 503)
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))

    def test_extract_jwt_exp_handles_valid_and_invalid_tokens(self):
        self.assertEqual(extract_jwt_exp(_make_jwt(exp=1700000000)), 1700000000.0)
        self.assertIsNone(extract_jwt_exp(_make_jwt(exp=None)))
        self.assertIsNone(extract_jwt_exp(_make_jwt(exp=True)))
        self.assertIsNone(extract_jwt_exp("not-a-jwt"))
        self.assertIsNone(extract_jwt_exp("a.!!!invalid-base64!!!.c"))

    def test_expired_jwt_blocks_local_contacts_view_and_flushes_session(self):
        expired_ts = int(time.time()) - 10
        session = self.client.session
        session[SESSION_USER_ID] = str(uuid.uuid4())
        session[SESSION_ACCESS_TOKEN] = _make_jwt(exp=expired_ts)
        session[SESSION_TOKEN_EXP] = float(expired_ts)
        session[SESSION_EMAIL] = "ivan@example.com"
        session.save()

        resp = self.client.get(reverse("wallet:contacts"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], f"{reverse('wallet:login')}?next=/contacts/")
        self.assertNotIn(SESSION_ACCESS_TOKEN, self.client.session)
