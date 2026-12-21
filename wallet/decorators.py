import base64
import json
import time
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
SESSION_TOKEN_EXP = "token_exp"


def extract_jwt_exp(token: str) -> float | None:
    """Decode JWT payload without verifying signature and extract numeric exp claim."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload_b64 = parts[1]
        padding = "=" * (-len(payload_b64) % 4)
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        exp = payload.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return None
        return float(exp)
    except Exception:
        return None


def _get_session_token_exp(request: HttpRequest) -> float | None:
    raw_exp = request.session.get(SESSION_TOKEN_EXP)
    if not isinstance(raw_exp, bool) and isinstance(raw_exp, (int, float)):
        return float(raw_exp)
    token = request.session.get(SESSION_ACCESS_TOKEN)
    if isinstance(token, str) and token:
        return extract_jwt_exp(token)
    return None


def is_authenticated(request: HttpRequest) -> bool:
    if not (
        request.session.get(SESSION_ACCESS_TOKEN)
        and request.session.get(SESSION_USER_ID)
    ):
        return False

    exp = _get_session_token_exp(request)
    if exp is None or time.time() >= exp:
        return False
    return True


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
    """Require a non-expired Go JWT in session; disable caching, flush on expiry/401, handle Go transient errors."""

    @never_cache
    @wraps(view_func)
    def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not is_authenticated(request):
            if request.session.get(SESSION_ACCESS_TOKEN):
                request.session.flush()
                messages.warning(request, "Сессия истекла. Войдите снова.")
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
