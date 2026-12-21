import time
import uuid
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from django.urls import reverse

from wallet.clients import GoAuthError, GoBusinessError, GoTransientError
from wallet.decorators import SESSION_ACCESS_TOKEN, SESSION_EMAIL, SESSION_TOKEN_EXP, SESSION_USER_ID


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


class AuthenticatedTestCase(TestCase):
    def setUp(self) -> None:
        self.user_id = str(uuid.uuid4())
        self.account_id = str(uuid.uuid4())
        self.sample_account = {
            "id": self.account_id,
            "currency": "RUB",
            "balance": 150050,
            "status": "ACTIVE",
            "created_at": "2026-12-19T10:00:00Z",
        }
        session = self.client.session
        session[SESSION_USER_ID] = self.user_id
        session[SESSION_ACCESS_TOKEN] = "valid-jwt"
        session[SESSION_TOKEN_EXP] = time.time() + 3600
        session[SESSION_EMAIL] = "ivan@example.com"
        session.save()


class DashboardAndAccountsTests(AuthenticatedTestCase):
    @patch("wallet.views.accounts.get_go_client")
    def test_dashboard_empty_state_and_no_store_header(self, mock_get_client):
        cm, _ = _mock_client_cm(list_accounts=[])
        mock_get_client.return_value = cm

        resp = self.client.get(reverse("wallet:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        self.assertContains(resp, "У вас пока нет открытых счетов")
        self.assertTrue(resp.context["can_create_account"])

    @patch("wallet.views.accounts.get_go_client")
    def test_dashboard_disables_create_when_10_non_closed_accounts(self, mock_get_client):
        ten_accounts = [
            {
                "id": str(uuid.uuid4()),
                "currency": "RUB",
                "balance": 0,
                "status": "ACTIVE",
                "created_at": "2026-12-19T10:00:00Z",
            }
            for _ in range(10)
        ]
        cm, _ = _mock_client_cm(list_accounts=ten_accounts)
        mock_get_client.return_value = cm

        resp = self.client.get(reverse("wallet:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["can_create_account"])
        self.assertContains(resp, "Достигнут лимит")

    @patch("wallet.views.accounts.get_go_client")
    def test_create_account_success_and_limit_error(self, mock_get_client):
        cm, mock_client = _mock_client_cm(
            create_account={"id": str(uuid.uuid4()), "currency": "USD", "balance": 0, "status": "ACTIVE"}
        )
        mock_get_client.return_value = cm

        resp = self.client.post(reverse("wallet:create_account"), {"currency": "USD"})
        self.assertRedirects(resp, reverse("wallet:dashboard"), fetch_redirect_response=False)
        mock_client.create_account.assert_called_once_with(access_token="valid-jwt", currency="USD")

        cm_err, _ = _mock_client_cm(
            create_account=GoBusinessError("ACCOUNT_LIMIT_REACHED", "limit", status_code=409)
        )
        mock_get_client.return_value = cm_err
        resp_err = self.client.post(reverse("wallet:create_account"), {"currency": "RUB"})
        self.assertRedirects(resp_err, reverse("wallet:dashboard"), fetch_redirect_response=False)


@override_settings(ENABLE_DEMO_DEPOSITS=True)
class DepositTests(AuthenticatedTestCase):
    @override_settings(ENABLE_DEMO_DEPOSITS=False)
    def test_deposit_forbidden_when_feature_flag_disabled(self):
        resp = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "10.00",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertEqual(resp.status_code, 403)

    @patch("wallet.views.accounts.get_go_client")
    def test_deposit_rejects_non_uuid_idempotency_key_and_over_limit(self, mock_get_client):
        cm, mock_client = _mock_client_cm(list_accounts=[self.sample_account])
        mock_get_client.return_value = cm

        bad_key_resp = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "10.00",
                "idempotency_key": "привет",
            },
        )
        self.assertEqual(bad_key_resp.status_code, 200)
        self.assertIn("idempotency_key", bad_key_resp.context["deposit_form"].errors)
        mock_client.deposit.assert_not_called()

        over_limit_resp = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "100000.01",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertEqual(over_limit_resp.status_code, 200)
        self.assertIn("amount", over_limit_resp.context["deposit_form"].errors)
        mock_client.deposit.assert_not_called()

    @patch("wallet.views.accounts.get_go_client")
    def test_deposit_success_converts_amount_to_minor_units(self, mock_get_client):
        idem_key = str(uuid.uuid4())
        cm, mock_client = _mock_client_cm(
            list_accounts=[self.sample_account],
            deposit={"transaction_id": "tx-dep-1", "type": "DEPOSIT", "status": "COMPLETED"},
        )
        mock_get_client.return_value = cm

        resp = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "250.75",
                "description": "  ",
                "idempotency_key": idem_key,
            },
        )
        self.assertRedirects(resp, reverse("wallet:dashboard"), fetch_redirect_response=False)
        mock_client.deposit.assert_called_once_with(
            access_token="valid-jwt",
            account_id=self.account_id,
            amount=25075,
            idempotency_key=idem_key,
            description=None,
        )

    @patch("wallet.views.accounts.get_go_client")
    def test_deposit_preserves_key_on_transient_and_rotates_on_business_error(self, mock_get_client):
        original_key = str(uuid.uuid4())

        # Transient error: must keep exact same Idempotency-Key
        cm_transient, _ = _mock_client_cm(
            list_accounts=[self.sample_account],
            deposit=GoTransientError("IDEMPOTENCY_IN_PROGRESS", "in progress", status_code=409),
        )
        mock_get_client.return_value = cm_transient

        resp_t = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "50.00",
                "idempotency_key": original_key,
            },
        )
        self.assertEqual(resp_t.status_code, 200)
        self.assertEqual(resp_t.context["deposit_form"]["idempotency_key"].value(), original_key)

        # Business error: must rotate Idempotency-Key to a new valid UUID
        cm_business, _ = _mock_client_cm(
            list_accounts=[self.sample_account],
            deposit=GoBusinessError("ACCOUNT_NOT_ACTIVE", "frozen", status_code=409),
        )
        mock_get_client.return_value = cm_business

        resp_b = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "50.00",
                "idempotency_key": original_key,
            },
        )
        self.assertEqual(resp_b.status_code, 200)
        new_key = resp_b.context["deposit_form"]["idempotency_key"].value()
        self.assertNotEqual(new_key, original_key)
        uuid.UUID(new_key)  # must be valid UUID

    @patch("wallet.views.accounts.get_go_client")
    def test_deposit_missing_admin_key_shows_single_config_error(self, mock_get_client):
        cm, _ = _mock_client_cm(
            list_accounts=[self.sample_account],
            deposit=GoTransientError(
                "ADMIN_KEY_NOT_CONFIGURED",
                "GO_ADMIN_API_KEY is not configured",
                user_message="Демо-пополнение не настроено на сервере.",
            ),
        )
        mock_get_client.return_value = cm

        resp = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "10.00",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Демо-пополнение не настроено на сервере.")
        self.assertNotContains(resp, "нажмите «Пополнить» повторно")

    @patch("wallet.views.accounts.get_go_client")
    def test_deposit_401_flushes_session_and_redirects_to_login(self, mock_get_client):
        cm, _ = _mock_client_cm(
            list_accounts=[self.sample_account],
            deposit=GoAuthError("UNAUTHORIZED", "expired", status_code=401),
        )
        mock_get_client.return_value = cm

        resp = self.client.post(
            reverse("wallet:deposit"),
            {
                "account_id": self.account_id,
                "amount": "10.00",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertRedirects(resp, reverse("wallet:login"), fetch_redirect_response=False)
        self.assertNotIn(SESSION_ACCESS_TOKEN, self.client.session)


class AccountHistoryTests(AuthenticatedTestCase):
    @patch("wallet.views.accounts.get_go_client")
    def test_history_renders_items_and_next_cursor(self, mock_get_client):
        cm, mock_client = _mock_client_cm(
            list_accounts=[self.sample_account],
            list_account_transactions={
                "items": [
                    {
                        "entry_id": str(uuid.uuid4()),
                        "transaction_id": str(uuid.uuid4()),
                        "type": "DEPOSIT",
                        "status": "COMPLETED",
                        "amount": 10000,
                        "description": "Initial topup",
                        "created_at": "2026-12-19T10:01:00Z",
                    },
                    {
                        "entry_id": str(uuid.uuid4()),
                        "transaction_id": str(uuid.uuid4()),
                        "type": "TRANSFER",
                        "status": "COMPLETED",
                        "amount": -2550,
                        "description": "Lunch",
                        "created_at": "2026-12-19T10:05:00Z",
                    },
                ],
                "limit": 20,
                "has_more": True,
                "next_cursor": "cursor_page_2",
            },
        )
        mock_get_client.return_value = cm

        url = reverse("wallet:account_transactions", args=[self.account_id])
        resp = self.client.get(url + "?cursor=cursor_page_1")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "+100.00 RUB")
        self.assertContains(resp, "-25.50 RUB")
        self.assertContains(resp, "cursor=cursor_page_2")
        mock_client.list_account_transactions.assert_called_once_with(
            access_token="valid-jwt",
            account_id=self.account_id,
            limit=20,
            cursor="cursor_page_1",
        )

    @patch("wallet.views.accounts.get_go_client")
    def test_history_invalid_cursor_shows_warning_and_reset_link(self, mock_get_client):
        cm, _ = _mock_client_cm(
            list_accounts=[self.sample_account],
            list_account_transactions=GoBusinessError("INVALID_INPUT", "invalid cursor", status_code=400),
        )
        mock_get_client.return_value = cm

        url = reverse("wallet:account_transactions", args=[self.account_id])
        resp = self.client.get(url + "?cursor=broken_cursor")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["cursor_error"])
        self.assertContains(resp, "Вернуться на первую страницу")

    @patch("wallet.views.accounts.get_go_client")
    def test_history_forbidden_redirects_to_dashboard(self, mock_get_client):
        cm, _ = _mock_client_cm(
            list_accounts=[self.sample_account],
            list_account_transactions=GoBusinessError("FORBIDDEN", "forbidden", status_code=403),
        )
        mock_get_client.return_value = cm

        other_acc_id = str(uuid.uuid4())
        resp = self.client.get(reverse("wallet:account_transactions", args=[other_acc_id]))
        self.assertRedirects(resp, reverse("wallet:dashboard"), fetch_redirect_response=False)
