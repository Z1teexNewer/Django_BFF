from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from wallet.decorators import SESSION_USER_ID, jwt_required
from wallet.forms import SavedContactForm
from wallet.models import SavedContact


@jwt_required
@require_http_methods(["GET", "POST"])
def contacts_view(request: HttpRequest) -> HttpResponse:
    user_id = request.session[SESSION_USER_ID]
    form = SavedContactForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                SavedContact.objects.create(
                    owner_user_id=user_id,
                    name=form.cleaned_data["name"],
                    account_id=form.cleaned_data["account_id"],
                    currency=form.cleaned_data["currency"],
                )
        except IntegrityError:
            form.add_error("account_id", "Контакт с таким UUID счёта уже сохранён.")
        else:
            messages.success(request, "Контакт сохранён.")
            return redirect("wallet:contacts")

    contacts = SavedContact.objects.filter(owner_user_id=user_id)
    return render(
        request,
        "wallet/contacts.html",
        {
            "form": form,
            "contacts": contacts,
        },
    )


@jwt_required
@require_POST
def delete_contact_view(request: HttpRequest, contact_id: int) -> HttpResponse:
    user_id = request.session[SESSION_USER_ID]
    contact = get_object_or_404(SavedContact, id=contact_id, owner_user_id=user_id)
    contact.delete()
    messages.info(request, "Контакт удалён.")
    return redirect("wallet:contacts")
