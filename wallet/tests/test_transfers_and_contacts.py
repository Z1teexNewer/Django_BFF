import time
import uuid
from unittest.mock import MagicMock, patch

from django.test import TestCase
from django.urls import reverse

from wallet.clients import GoAuthError, GoBusinessError, GoTransientError
from wallet.decorators import SESSION_ACCESS_TOKEN, SESSION_EMAIL, SESSION_TOKEN_EXP, SESSION_USER_ID
from wallet.models import Currency, SavedContact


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


class BaseWalletTestCase(TestCase):
    def setUp(self) -> None:
        self.user_id = str(uuid.uuid4())
        self.other_user_id = str(uuid.uuid4())
        self.from_account_id = str(uuid.uuid4())
        self.to_account_id = str(uuid.uuid4())
        self.active_account = {
            "id": self.from_account_id,
            "currency": "RUB",
            "balance": 50000,
            "status": "ACTIVE",
            "created_at": "2026-12-19T10:00:00Z",
        }
        session = self.client.session
        session[SESSION_USER_ID] = self.user_id
        session[SESSION_ACCESS_TOKEN] = "valid-jwt"
        session[SESSION_TOKEN_EXP] = time.time() + 3600
        session[SESSION_EMAIL] = "ivan@example.com"
        session.save()


class ContactsTests(BaseWalletTestCase):
    def test_contacts_list_isolated_by_owner_user_id(self):
        own = SavedContact.objects.create(
            owner_user_id=self.user_id,
            name="Алиса",
            account_id=self.to_account_id,
            currency=Currency.RUB,
        )
        SavedContact.objects.create(
            owner_user_id=self.other_user_id,
            name="Чужой контакт",
            account_id=uuid.uuid4(),
            currency=Currency.USD,
        )

        resp = self.client.get(reverse("wallet:contacts"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, own.name)
        self.assertNotContains(resp, "Чужой контакт")

    def test_create_contact_and_reject_duplicate_account(self):
        payload = {
            "name": "Алиса",
            "account_id": self.to_account_id,
            "currency": "RUB",
        }
        resp = self.client.post(reverse("wallet:contacts"), payload)
        self.assertRedirects(resp, reverse("wallet:contacts"), fetch_redirect_response=False)
        self.assertEqual(SavedContact.objects.filter(owner_user_id=self.user_id).count(), 1)

        dup_resp = self.client.post(reverse("wallet:contacts"), payload)
        self.assertEqual(dup_resp.status_code, 200)
        self.assertIn("account_id", dup_resp.context["form"].errors)

    def test_delete_contact_blocks_idor_and_requires_post(self):
        other_contact = SavedContact.objects.create(
            owner_user_id=self.other_user_id,
            name="Чужой",
            account_id=uuid.uuid4(),
            currency=Currency.RUB,
        )
        own_contact = SavedContact.objects.create(
            owner_user_id=self.user_id,
            name="Свой",
            account_id=self.to_account_id,
            currency=Currency.RUB,
        )

        # GET not allowed
        get_resp = self.client.get(reverse("wallet:delete_contact", args=[own_contact.id]))
        self.assertEqual(get_resp.status_code, 405)

        # Deleting another user's contact must return 404 and keep it intact
        idor_resp = self.client.post(reverse("wallet:delete_contact", args=[other_contact.id]))
        self.assertEqual(idor_resp.status_code, 404)
        self.assertTrue(SavedContact.objects.filter(id=other_contact.id).exists())

        # Deleting own contact succeeds
        ok_resp = self.client.post(reverse("wallet:delete_contact", args=[own_contact.id]))
        self.assertRedirects(ok_resp, reverse("wallet:contacts"), fetch_redirect_response=False)
        self.assertFalse(SavedContact.objects.filter(id=own_contact.id).exists())


class TransferTests(BaseWalletTestCase):
    @patch("wallet.views.transfers.get_go_client")
    def test_transfer_empty_state_when_no_active_accounts(self, mock_get_client):
        cm, _ = _mock_client_cm(list_accounts=[])
        mock_get_client.return_value = cm

        resp = self.client.get(reverse("wallet:transfer"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "У вас нет активных счетов для перевода")

    @patch("wallet.views.transfers.get_go_client")
    def test_transfer_rejects_same_account_and_non_uuid_idempotency_key(self, mock_get_client):
        cm, mock_client = _mock_client_cm(list_accounts=[self.active_account])
        mock_get_client.return_value = cm

        same_resp = self.client.post(
            reverse("wallet:transfer"),
            {
                "from_account_id": self.from_account_id,
                "to_account_id": self.from_account_id,
                "amount": "10.00",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertEqual(same_resp.status_code, 200)
        self.assertIn("to_account_id", same_resp.context["form"].errors)
        mock_client.transfer.assert_not_called()

        bad_key_resp = self.client.post(
            reverse("wallet:transfer"),
            {
                "from_account_id": self.from_account_id,
                "to_account_id": self.to_account_id,
                "amount": "10.00",
                "idempotency_key": "привет",
            },
        )
        self.assertEqual(bad_key_resp.status_code, 200)
        self.assertIn("idempotency_key", bad_key_resp.context["form"].errors)
        mock_client.transfer.assert_not_called()

    @patch("wallet.views.transfers.get_go_client")
    def test_transfer_success_prg_receipt_shown_once(self, mock_get_client):
        idem_key = str(uuid.uuid4())
        tx_id = str(uuid.uuid4())
        cm, mock_client = _mock_client_cm(
            list_accounts=[self.active_account],
            transfer={
                "transaction_id": tx_id,
                "type": "TRANSFER",
                "status": "COMPLETED",
                "description": "За обед",
                "created_at": "2026-12-19T12:00:00Z",
            },
        )
        mock_get_client.return_value = cm

        post_resp = self.client.post(
            reverse("wallet:transfer"),
            {
                "from_account_id": self.from_account_id,
                "to_account_id": self.to_account_id,
                "amount": "15.50",
                "description": "  За обед  ",
                "idempotency_key": idem_key,
            },
        )
        self.assertRedirects(post_resp, reverse("wallet:transfer"), fetch_redirect_response=False)
        mock_client.transfer.assert_called_once_with(
            access_token="valid-jwt",
            from_account_id=self.from_account_id,
            to_account_id=self.to_account_id,
            amount=1550,
            idempotency_key=idem_key,
            description="За обед",
        )

        # First GET displays receipt and pops it from session
        get_first = self.client.get(reverse("wallet:transfer"))
        self.assertEqual(get_first.status_code, 200)
        self.assertContains(get_first, tx_id)
        self.assertContains(get_first, "15.50 RUB")

        # Second GET no longer shows old receipt
        get_second = self.client.get(reverse("wallet:transfer"))
        self.assertEqual(get_second.status_code, 200)
        self.assertNotContains(get_second, tx_id)

    @patch("wallet.views.transfers.get_go_client")
    def test_transfer_preserves_key_on_transient_and_rotates_on_business_error(self, mock_get_client):
        original_key = str(uuid.uuid4())

        # Transient error: preserve exact same Idempotency-Key
        cm_t, _ = _mock_client_cm(
            list_accounts=[self.active_account],
            transfer=GoTransientError("DEADLOCK_RETRY_EXHAUSTED", "deadlock", status_code=503),
        )
        mock_get_client.return_value = cm_t

        resp_t = self.client.post(
            reverse("wallet:transfer"),
            {
                "from_account_id": self.from_account_id,
                "to_account_id": self.to_account_id,
                "amount": "20.00",
                "idempotency_key": original_key,
            },
        )
        self.assertEqual(resp_t.status_code, 200)
        self.assertEqual(resp_t.context["form"]["idempotency_key"].value(), original_key)

        # Business error: rotate Idempotency-Key to a new valid UUID
        cm_b, _ = _mock_client_cm(
            list_accounts=[self.active_account],
            transfer=GoBusinessError("INSUFFICIENT_FUNDS", "no funds", status_code=409),
        )
        mock_get_client.return_value = cm_b

        resp_b = self.client.post(
            reverse("wallet:transfer"),
            {
                "from_account_id": self.from_account_id,
                "to_account_id": self.to_account_id,
                "amount": "20.00",
                "idempotency_key": original_key,
            },
        )
        self.assertEqual(resp_b.status_code, 200)
        new_key = resp_b.context["form"]["idempotency_key"].value()
        self.assertNotEqual(new_key, original_key)
        uuid.UUID(new_key)

    @patch("wallet.views.transfers.get_go_client")
    def test_transfer_401_flushes_session_and_redirects_to_login(self, mock_get_client):
        cm, _ = _mock_client_cm(
            list_accounts=[self.active_account],
            transfer=GoAuthError("UNAUTHORIZED", "expired", status_code=401),
        )
        mock_get_client.return_value = cm

        resp = self.client.post(
            reverse("wallet:transfer"),
            {
                "from_account_id": self.from_account_id,
                "to_account_id": self.to_account_id,
                "amount": "10.00",
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        self.assertRedirects(resp, reverse("wallet:login"), fetch_redirect_response=False)
        self.assertNotIn(SESSION_ACCESS_TOKEN, self.client.session)
