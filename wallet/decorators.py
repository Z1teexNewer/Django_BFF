from functools import wraps
from urllib.parse import quote

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache

from wallet.clients import GoAuthError, GoTransientError

SESSION_ACCESS_TOKEN = "access_token"
SESSION_USER_ID = "user_id"
SESSION_EMAIL = "email"


def is_authenticated(request: HttpRequest) -> bool:
    return bool(
        request.session.get(SESSION_ACCESS_TOKEN)
        and request.session.get(SESSION_USER_ID)
    )


def get_safe_next_url(request: HttpRequest, default_url: str) -> str:
    candidate = request.POST.get("next") or request.GET.get("next") or ""
    candidate = candidate.strip()
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return default_url


def _redirect_to_login(request: HttpRequest) -> HttpResponse:
    login_url = reverse("wallet:login")
    if request.method == "GET":
        next_path = request.get_full_path()
        if next_path and next_path != login_url:
            return redirect(f"{login_url}?next={quote(next_path, safe='/?=&')}")
    return redirect(login_url)


def jwt_required(view_func):
    """Require a Go JWT in session; disable caching, flush session on 401, handle Go unavailability."""

    @never_cache
    @wraps(view_func)
    def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not is_authenticated(request):
            return _redirect_to_login(request)

        try:
            return view_func(request, *args, **kwargs)
        except GoAuthError:
            request.session.flush()
            messages.warning(request, "Сессия истекла. Войдите снова.")
            return _redirect_to_login(request)
        except GoTransientError as exc:
            return render(
                request,
                "wallet/service_unavailable.html",
                {"error_message": exc.user_message},
                status=503,
            )

    return wrapper

