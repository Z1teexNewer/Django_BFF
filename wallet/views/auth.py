from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from wallet.clients import GoLedgerError, get_go_client
from wallet.decorators import (
    SESSION_ACCESS_TOKEN,
    SESSION_EMAIL,
    SESSION_TOKEN_EXP,
    SESSION_USER_ID,
    extract_jwt_exp,
    get_safe_next_url,
    is_authenticated,
)
from wallet.forms import LoginForm, RegisterForm


def _store_auth_session(
    request: HttpRequest, *, user_id: str, access_token: str, email: str
) -> None:
    token_exp = extract_jwt_exp(access_token)
    request.session.cycle_key()
    request.session[SESSION_USER_ID] = user_id
    request.session[SESSION_ACCESS_TOKEN] = access_token
    request.session[SESSION_EMAIL] = email.strip().lower()
    if token_exp is not None:
        request.session[SESSION_TOKEN_EXP] = token_exp


@never_cache
@sensitive_post_parameters("password", "password_confirm")
@require_http_methods(["GET", "POST"])
def register_view(request: HttpRequest) -> HttpResponse:
    if is_authenticated(request):
        return redirect("wallet:dashboard")

    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        try:
            with get_go_client() as client:
                data = client.register(
                    username=form.cleaned_data["username"],
                    email=email,
                    password=form.cleaned_data["password"],
                )
        except GoLedgerError as exc:
            form.add_error(None, exc.user_message)
        else:
            _store_auth_session(
                request,
                user_id=data["user_id"],
                access_token=data["access_token"],
                email=email,
            )
            messages.success(request, "Регистрация выполнена.")
            return redirect("wallet:dashboard")

    return render(request, "wallet/register.html", {"form": form})


@never_cache
@sensitive_post_parameters("password")
@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    if is_authenticated(request):
        return redirect("wallet:dashboard")

    safe_next = get_safe_next_url(request, "")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        try:
            with get_go_client() as client:
                data = client.login(
                    email=email,
                    password=form.cleaned_data["password"],
                )
        except GoLedgerError as exc:
            form.add_error(None, exc.user_message)
        else:
            _store_auth_session(
                request,
                user_id=data["user_id"],
                access_token=data["access_token"],
                email=email,
            )
            return redirect(safe_next or reverse("wallet:dashboard"))

    return render(
        request,
        "wallet/login.html",
        {
            "form": form,
            "next_url": safe_next,
        },
    )


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    request.session.flush()
    messages.info(request, "Вы вышли из аккаунта.")
    return redirect("wallet:login")
