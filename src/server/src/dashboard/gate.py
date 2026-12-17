"""Passwordless entry to the player pages. Never sign up a new account."""

import logging

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from core.models import Player, User
from login.adapters import UnifiedRequestLoginCodeForm
from login.limits import LoginThrottled, login_attempt
from login.utils import (
    CodeResult, check_login_code, clear_login_state, has_live_code,
    seconds_until_resend_allowed, send_login_code,
)
from login.views import EXPIRED_ERROR, SEND_LIMIT_ERROR

logger = logging.getLogger(__name__)
SESSION_KEY = "dashboard_login"


def validate_player_id(player_id):
    if player_id is not None and not 0 < player_id < 2**63:
        raise Http404


def _destination(player_id):
    if player_id is None:
        return reverse("dashboard:index")
    return reverse("dashboard:player", args=[player_id])


def _form(request, player_id, *, code=False, error=None):
    args = [] if player_id is None else [player_id]
    template = "dashboard/login.html"
    if request.htmx:
        template += "#form"
    return render(request, template, {
        "player_id": player_id,
        "send_url": reverse("dashboard:login", args=args),
        "verify_url": reverse("dashboard:verify", args=args),
        "start_url": _destination(player_id),
        "code_step": code,
        "error": error,
    })


def page(request, player_id=None):
    """Only canonical, full HTML visits get a gate. Default deny new endpoints."""
    if (
        request.method != "GET" or request.htmx
        or request.resolver_match.url_name not in ("index", "player")
        or request.get_preferred_type(("text/html", "application/json")) != "text/html"
    ):
        raise Http404
    validate_player_id(player_id)
    if player_id is not None and not request.user.is_authenticated and not Player.objects.filter(pk=player_id).exists():
        raise Http404
    return _form(request, player_id)


def _manager(email, player_id):
    users = User.objects.filter(email__iexact=email, is_active=True)
    if player_id is None:
        users = users.filter(manager__player__isnull=False)
    else:
        users = users.filter(manager__player=player_id)
    try:
        # A user may manage several players. Never pick between distinct
        # accounts whose email addresses differ only in case.
        return users.distinct().get()
    except (User.DoesNotExist, User.MultipleObjectsReturned):
        return None


def _issue(request, player_id, email, state):
    with login_attempt(request, email, verify=False):
        user = _manager(email, player_id)
        try:
            # A failed queue write must not reveal a match or roll back limits.
            with transaction.atomic():
                send_login_code(request, user.email if user else email, state=state, deliver=bool(user))
        except LoginThrottled:
            raise
        except Exception:
            logger.error("Could not queue a dashboard sign-in code")
            user = None
            send_login_code(request, email, state=state, deliver=False)
        state.update(player_id=player_id, user_id=user.pk if user else None)
        request.session[SESSION_KEY] = state


@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("email")
def login(request, player_id=None):
    if not settings.OPERATOR_DASHBOARD_ENABLED:
        raise Http404
    if request.method == "GET":
        # Old dashboard sign-in links carried a numeric next. Never use it
        # as a URL or let it override the destination of a form submission.
        target = request.GET.get("next", "")
        if player_id is None and len(target) <= 19 and target.isascii() and target.isdecimal():
            player_id = int(target)
        validate_player_id(player_id)
        return redirect(_destination(player_id))

    validate_player_id(player_id)
    state = request.session.get(SESSION_KEY, {})
    same_target = state.get("player_id") == player_id
    if "resend" in request.POST:
        if not same_target or not state.get("login_email"):
            return _form(request, player_id, error=EXPIRED_ERROR)
        email = state["login_email"]
    else:
        form = UnifiedRequestLoginCodeForm(request.POST)
        if not form.is_valid():
            return _form(request, player_id, error="Enter a valid email address.")
        email = form.cleaned_data["email"]

    same_address = same_target and state.get("login_email", "").lower() == email.lower()
    wait = seconds_until_resend_allowed(request, state=state)
    if same_address and wait and has_live_code(request, state=state):
        return _form(request, player_id, code=True, error=f"You can request a new code in {wait} seconds.")
    try:
        _issue(request, player_id, email, state)
    except LoginThrottled:
        live = same_address and has_live_code(request, state=state)
        return _form(request, player_id, code=live, error=SEND_LIMIT_ERROR)
    return _form(request, player_id, code=True)


@never_cache
@require_POST
@sensitive_post_parameters("code")
def verify(request, player_id=None):
    if not settings.OPERATOR_DASHBOARD_ENABLED:
        raise Http404
    validate_player_id(player_id)
    state = request.session.get(SESSION_KEY, {})
    email = state.get("login_email")
    if not email or state["player_id"] != player_id:
        return _form(request, player_id, error=EXPIRED_ERROR)

    try:
        result = check_login_code(request, email, request.POST.get("code", "").strip(), state=state)
    except LoginThrottled:
        return _form(request, player_id, code=True, error="Too many attempts. Please try again later.")
    if result == CodeResult.INVALID:
        return _form(request, player_id, code=True, error="Invalid code. Please try again.")

    request.session.pop(SESSION_KEY)
    clear_login_state(request, state=state)
    if result == CodeResult.EXHAUSTED:
        return _form(request, player_id, error="Too many incorrect attempts. Please request a new code.")
    if result == CodeResult.VALID and state["user_id"] is not None:
        # Check current ownership, active status and address again. A code
        # must not follow a reassignment, even to the same email address.
        user = _manager(email, player_id)
        if user and user.pk == state["user_id"]:
            auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            destination = _destination(player_id)
            if request.htmx:
                return HttpResponse(headers={"HX-Redirect": destination})
            return redirect(destination)
    return _form(request, player_id, error=EXPIRED_ERROR)
