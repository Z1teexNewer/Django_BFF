import uuid

from django.conf import settings
from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from wallet.clients import (
    GoBusinessError,
    GoTransientError,
    format_minor,
    get_go_client,
)
from wallet.decorators import SESSION_ACCESS_TOKEN, jwt_required
from wallet.forms import CreateAccountForm, DepositForm
from wallet.services import (
    build_dashboard_context,
    filter_active_accounts,
    find_account_currency,
    parse_created_at,
)


@jwt_required
@require_GET
def dashboard_view(request: HttpRequest) -> HttpResponse:
    access_token = request.session[SESSION_ACCESS_TOKEN]
    with get_go_client() as client:
        accounts = client.list_accounts(access_token)

    return render(
        request,
        "wallet/dashboard.html",
        build_dashboard_context(request, accounts),
    )


@jwt_required
@require_POST
def create_account_view(request: HttpRequest) -> HttpResponse:
    access_token = request.session[SESSION_ACCESS_TOKEN]
    form = CreateAccountForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Выберите корректную валюту счёта.")
        return redirect("wallet:dashboard")

    try:
        with get_go_client() as client:
            acc = client.create_account(
                access_token=access_token,
                currency=form.cleaned_data["currency"],
            )
    except (GoBusinessError, GoTransientError) as exc:
        messages.error(request, exc.user_message)
    else:
        messages.success(
            request,
            f"Открыт новый счёт в валюте {acc.get('currency', form.cleaned_data['currency'])}.",
        )

    return redirect("wallet:dashboard")


@jwt_required
@require_POST
def deposit_view(request: HttpRequest) -> HttpResponse:
    if not settings.ENABLE_DEMO_DEPOSITS:
        return HttpResponseForbidden("Демо-пополнение отключено.")

    access_token = request.session[SESSION_ACCESS_TOKEN]
    with get_go_client() as client:
        accounts = client.list_accounts(access_token)
        active_accounts = filter_active_accounts(accounts)

        form = DepositForm(request.POST, accounts=active_accounts)
        if not form.is_valid():
            return render(
                request,
                "wallet/dashboard.html",
                build_dashboard_context(request, accounts, deposit_form=form),
            )

        account_id = form.cleaned_data["account_id"]
        amount_minor = form.cleaned_data["amount"]
        idempotency_key = form.cleaned_data["idempotency_key"]
        description = form.cleaned_data["description"]

        try:
            tx = client.deposit(
                access_token=access_token,
                account_id=account_id,
                amount=amount_minor,
                idempotency_key=idempotency_key,
                description=description,
            )
        except GoTransientError as exc:
            if exc.code == "ADMIN_KEY_NOT_CONFIGURED":
                error_text = exc.user_message
            else:
                # Preserve the same Idempotency-Key so the user can retry safely.
                error_text = (
                    f"{exc.user_message} Ключ операции сохранён — нажмите «Пополнить» повторно "
                    "(двойного зачисления не будет)."
                )
            form.add_error(None, error_text)
            return render(
                request,
                "wallet/dashboard.html",
                build_dashboard_context(request, accounts, deposit_form=form),
            )
        except GoBusinessError as exc:
            refreshed_form = DepositForm.with_rotated_key(
                request.POST,
                accounts=active_accounts,
                error_message=exc.user_message,
            )
            return render(
                request,
                "wallet/dashboard.html",
                build_dashboard_context(request, accounts, deposit_form=refreshed_form),
            )

    currency = find_account_currency(active_accounts, account_id)
    tx_id = tx.get("transaction_id", "")
    messages.success(
        request,
        f"Счёт пополнен на {format_minor(amount_minor, currency)}. ID транзакции: {tx_id}",
    )
    return redirect("wallet:dashboard")


@jwt_required
@require_GET
def account_transactions_view(request: HttpRequest, account_id: uuid.UUID) -> HttpResponse:
    access_token = request.session[SESSION_ACCESS_TOKEN]
    account_id_str = str(account_id)
    cursor = request.GET.get("cursor", "").strip() or None

    with get_go_client() as client:
        accounts = client.list_accounts(access_token)
        account = next((acc for acc in accounts if str(acc.get("id")) == account_id_str), None)

        try:
            page = client.list_account_transactions(
                access_token=access_token,
                account_id=account_id_str,
                limit=20,
                cursor=cursor,
            )
        except GoBusinessError as exc:
            if exc.code == "INVALID_INPUT" and cursor:
                return render(
                    request,
                    "wallet/history.html",
                    {
                        "account": account,
                        "account_id": account_id_str,
                        "items": [],
                        "has_more": False,
                        "next_cursor": None,
                        "current_cursor": cursor,
                        "cursor_error": True,
                    },
                )
            if exc.code in {"ACCOUNT_NOT_FOUND", "FORBIDDEN"}:
                messages.error(request, exc.user_message)
                return redirect("wallet:dashboard")
            return render(
                request,
                "wallet/history.html",
                {
                    "account": account,
                    "account_id": account_id_str,
                    "items": [],
                    "has_more": False,
                    "next_cursor": None,
                    "current_cursor": cursor,
                    "error_message": exc.user_message,
                },
            )

    raw_items = page.get("items")
    items = [parse_created_at(item) for item in raw_items] if isinstance(raw_items, list) else []

    return render(
        request,
        "wallet/history.html",
        {
            "account": account,
            "account_id": account_id_str,
            "items": items,
            "has_more": bool(page.get("has_more", False)),
            "next_cursor": page.get("next_cursor"),
            "current_cursor": cursor,
            "cursor_error": False,
        },
    )
