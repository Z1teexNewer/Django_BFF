import uuid

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from wallet.clients import GoBusinessError, GoTransientError, get_go_client
from wallet.decorators import SESSION_ACCESS_TOKEN, SESSION_USER_ID, jwt_required
from wallet.forms import TransferForm
from wallet.models import SavedContact
from wallet.services import (
    build_transfer_receipt,
    filter_active_accounts,
    find_account_currency,
)

SESSION_TRANSFER_RECEIPT = "last_transfer_receipt"


def _render_transfer(
    request: HttpRequest,
    *,
    form: TransferForm,
    active_accounts: list[dict],
    contacts: list[SavedContact],
    receipt: dict | None = None,
) -> HttpResponse:
    return render(
        request,
        "wallet/transfer.html",
        {
            "form": form,
            "active_accounts": active_accounts,
            "contacts": contacts,
            "receipt": receipt,
        },
    )


@jwt_required
@require_http_methods(["GET", "POST"])
def transfer_view(request: HttpRequest) -> HttpResponse:
    access_token = request.session[SESSION_ACCESS_TOKEN]
    user_id = request.session[SESSION_USER_ID]

    with get_go_client() as client:
        accounts = client.list_accounts(access_token)
        active_accounts = filter_active_accounts(accounts)
        contacts = list(SavedContact.objects.filter(owner_user_id=user_id))

        if request.method == "GET":
            receipt = request.session.pop(SESSION_TRANSFER_RECEIPT, None)
            form = TransferForm(
                accounts=active_accounts,
                initial={"idempotency_key": str(uuid.uuid4())},
            )
            return _render_transfer(
                request,
                form=form,
                active_accounts=active_accounts,
                contacts=contacts,
                receipt=receipt,
            )

        form = TransferForm(request.POST, accounts=active_accounts)
        if not form.is_valid():
            return _render_transfer(
                request,
                form=form,
                active_accounts=active_accounts,
                contacts=contacts,
            )

        from_account_id = form.cleaned_data["from_account_id"]
        to_account_id = form.cleaned_data["to_account_id"]
        amount_minor = form.cleaned_data["amount"]
        idempotency_key = form.cleaned_data["idempotency_key"]
        description = form.cleaned_data["description"]

        try:
            tx = client.transfer(
                access_token=access_token,
                from_account_id=from_account_id,
                to_account_id=to_account_id,
                amount=amount_minor,
                idempotency_key=idempotency_key,
                description=description,
            )
        except GoTransientError as exc:
            # Preserve the same Idempotency-Key so the user can retry safely.
            form.add_error(
                None,
                f"{exc.user_message} Ключ операции сохранён — нажмите «Перевести» ещё раз (двойного списания не будет).",
            )
            return _render_transfer(
                request,
                form=form,
                active_accounts=active_accounts,
                contacts=contacts,
            )
        except GoBusinessError as exc:
            refreshed_form = TransferForm.with_rotated_key(
                request.POST,
                accounts=active_accounts,
                error_message=exc.user_message,
            )
            return _render_transfer(
                request,
                form=refreshed_form,
                active_accounts=active_accounts,
                contacts=contacts,
            )

    currency = find_account_currency(active_accounts, from_account_id)
    request.session[SESSION_TRANSFER_RECEIPT] = build_transfer_receipt(
        tx,
        from_account_id=from_account_id,
        to_account_id=to_account_id,
        amount_minor=amount_minor,
        currency=currency,
    )
    messages.success(request, "Перевод выполнен.")
    return redirect("wallet:transfer")
