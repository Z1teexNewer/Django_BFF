import uuid
from typing import Any

from django.conf import settings
from django.http import HttpRequest
from django.utils.dateparse import parse_datetime

from wallet.clients.money import format_minor
from wallet.decorators import SESSION_EMAIL, SESSION_USER_ID
from wallet.forms import CreateAccountForm, DepositForm

MAX_NON_CLOSED_ACCOUNTS = 10


def parse_created_at(item: dict[str, Any]) -> dict[str, Any]:
    copied = dict(item)
    raw = copied.get("created_at")
    if isinstance(raw, str):
        parsed = parse_datetime(raw)
        if parsed is not None:
            copied["created_at_dt"] = parsed
    return copied


def filter_active_accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [acc for acc in accounts if acc.get("status") == "ACTIVE"]


def find_account_currency(accounts: list[dict[str, Any]], account_id: str) -> str:
    return next(
        (str(acc.get("currency", "")) for acc in accounts if str(acc.get("id")) == account_id),
        "",
    )


def build_dashboard_context(
    request: HttpRequest,
    accounts: list[dict[str, Any]],
    *,
    create_account_form: CreateAccountForm | None = None,
    deposit_form: DepositForm | None = None,
) -> dict[str, Any]:
    parsed_accounts = [parse_created_at(acc) for acc in accounts]
    active_accounts = filter_active_accounts(parsed_accounts)
    non_closed_count = sum(1 for acc in parsed_accounts if acc.get("status") != "CLOSED")

    if create_account_form is None:
        create_account_form = CreateAccountForm()

    enable_demo_deposits = bool(settings.ENABLE_DEMO_DEPOSITS)
    if deposit_form is None and enable_demo_deposits and active_accounts:
        deposit_form = DepositForm(
            accounts=active_accounts,
            initial={"idempotency_key": str(uuid.uuid4())},
        )

    return {
        "user_email": request.session.get(SESSION_EMAIL, ""),
        "user_id": request.session.get(SESSION_USER_ID, ""),
        "accounts": parsed_accounts,
        "active_accounts": active_accounts,
        "non_closed_count": non_closed_count,
        "max_accounts": MAX_NON_CLOSED_ACCOUNTS,
        "can_create_account": non_closed_count < MAX_NON_CLOSED_ACCOUNTS,
        "create_account_form": create_account_form,
        "enable_demo_deposits": enable_demo_deposits,
        "demo_deposit_max_amount": settings.DEMO_DEPOSIT_MAX_AMOUNT,
        "deposit_form": deposit_form,
    }


def build_transfer_receipt(
    tx: dict[str, Any],
    *,
    from_account_id: str,
    to_account_id: str,
    amount_minor: int,
    currency: str,
) -> dict[str, Any]:
    return {
        "transaction_id": tx.get("transaction_id", ""),
        "status": tx.get("status", "COMPLETED"),
        "from_account_id": from_account_id,
        "to_account_id": to_account_id,
        "amount_formatted": format_minor(amount_minor, currency),
        "description": tx.get("description") or "",
        "created_at": tx.get("created_at", ""),
    }
