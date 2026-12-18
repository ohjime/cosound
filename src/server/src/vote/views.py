import json
from urllib.parse import urlencode

from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Subquery
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from core.forms import CommentForm
from core.models import Comment, Cosound, Listener, Player, Sound
from core.predict import Algorithm
from core.utils import show_modal
from login.views import _authenticate_anonymously
from vote.links import vote_key, vote_player
from vote.models import Vote
from vote.utils import (
    build_vote_card_context,
    build_vote_context,
    build_vote_page_context,
    get_throttle_seconds_left,
    local_discussion_context,
    record_listener_presence,
    resolve_vote_attribution,
    serialize_player_for_carousel,
    waiting_for_mix,
    wake_disabled,
)


@require_GET
def voter_index(request):
    return render(request, "vote/index.html", build_vote_page_context(request))


@require_GET
def vote_initial(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")
    return render(request, "vote/index.html#initial", build_vote_page_context(request))


@require_GET
def vote_tab(request):
    return render(request, "vote/index.html#tab_vote", build_vote_page_context(request))


@never_cache
@require_GET
def vote_card(request):
    context = build_vote_card_context(request)
    if context["player"] is None:
        raise Http404
    return render(request, "vote/index.html#display", context)


@never_cache
@require_GET
def vote_layers(request):
    # Refresh the same public carousel even when the program post is a draft.
    # Polling must never count as another visit or wake the room.
    players = Player.objects.only("token", "sleeping", "playing", "control_mode", "control_hold_until")
    player = vote_player(players, request.GET.get("player"))
    if player is None:
        raise Http404
    waiting = waiting_for_mix(player)
    state = {
        "sleeping": waiting,
        "layers": [] if waiting else serialize_player_for_carousel(player, request.user),
    }
    if wake_disabled(player):
        state["wake_disabled"] = True
    return JsonResponse(state)


@require_GET
def vote_about(request):
    return render(request, "app/home.html#tab_about")


def _published_player(request, **filters):
    players = Player.objects.select_related("program__post").filter(
        program__post__publication_date__isnull=False, **filters,
    )
    player = vote_player(players, request.GET.get("player"))
    if player is None:
        raise Http404
    return player


@never_cache
@require_GET
def recent_voters(request):
    player = _published_player(request)
    room_votes = Vote.objects.filter(player=player)
    newest_vote = room_votes.filter(voter_id=OuterRef("voter_id")).order_by(
        "-created_at", "-pk"
    ).values("pk")[:1]
    votes = (
        room_votes.filter(pk=Subquery(newest_vote))
        .select_related("voter__user")
        .order_by("-created_at", "-pk")[:3]
    )
    show_names = request.user.is_authenticated and not request.user.is_anonymous_account
    rows = []
    for vote in votes:
        voter = vote.voter.user
        anonymous = voter.is_anonymous_account
        # Guest aliases and avatars are their CoSound persona. Keep the existing
        # visibility rule for registered accounts and redact all profiles for signed-out visitors.
        show_profile = request.user.is_authenticated if anonymous else show_names
        rows.append({
            "name": voter.username if show_profile else "Anonymous voter" if anonymous else "Listener",
            "avatar_url": voter.avatar_url if show_profile else "",
            "anonymous": anonymous,
            "action": "Upvoted" if vote.pleasant == Vote.UPVOTE else "Downvoted",
            "voted_at": vote.created_at,
        })
    return render(request, "vote/recent_voters.html", {"recent_voters": rows})


def get_player_program(request, slug):
    return _published_player(request, program__post__slug=slug).program


@require_GET
def local_discussion(request, slug):
    program = get_player_program(request, slug)
    context = local_discussion_context(
        request, program, request.GET.get("page", 1)
    )
    return render(request, "vote/discussion.html", context)


@require_POST
def create_local_comment(request, slug):
    program = get_player_program(request, slug)
    if not request.user.is_authenticated:
        return HttpResponse("Sign in to comment.", status=403)
    form = CommentForm(request.POST)
    if form.is_valid():
        try:
            with transaction.atomic():
                Comment.objects.create(
                    post=program.post,
                    user=request.user,
                    body=form.cleaned_data["body"],
                )
        except IntegrityError:
            # One response per listener, including simultaneous submissions.
            pass
        if not request.htmx:
            query = request.GET.copy()
            query.pop("page", None)
            return redirect(
                f"{reverse('vote:vote')}?{query.urlencode()}"
                f"#local-discussion-{program.pk}"
            )
        form = None
    return render(
        request,
        "vote/discussion.html",
        local_discussion_context(request, program, form=form),
    )


def _activation_unavailable(message, *, disabled=False):
    detail = {"message": message}
    if disabled:
        detail["disabled"] = True
    response = HttpResponse("")
    response["HX-Trigger"] = json.dumps({"player-activation-unavailable": detail})
    return response


def _wake_disabled_response(player):
    if player.playing.paused:
        return _activation_unavailable("Voting is paused until playback resumes.", disabled=True)
    return _activation_unavailable(
        "Manual control is on. Only the manager can wake this room.", disabled=True,
    )


@require_POST
def submit_vote(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")

    context = build_vote_context(request)
    player = context["player"]
    choice = context["choice"]
    pleasant = request.POST.get("pleasant", choice)
    activation_requested = request.POST.get("activation") == "1"
    anonymous_requested = request.POST.get("anonymous") == "1"

    if player is None or pleasant not in ("0", "1"):
        if activation_requested:
            return _activation_unavailable("This room is unavailable. Please check the voting link.")
        response = HttpResponse("")
        response["HX-Trigger"] = json.dumps(
            {"vote-throttled": {"seconds_left": 60}}
        )
        return response

    should_awaken = False
    awaken_listener = None

    with transaction.atomic():
        player = (
            Player.objects.select_for_update()
            .select_related("program")
            .get(pk=player.pk)
        )

        # A stale Wake up button or vote can arrive after a manager paused
        # playback. Recheck the room before creating a guest or asking for login.
        if wake_disabled(player):
            return _wake_disabled_response(player)

        if not request.user.is_authenticated:
            if anonymous_requested:
                try:
                    _authenticate_anonymously(request)
                except Exception:
                    if activation_requested:
                        return _activation_unavailable("Could not activate anonymously. Please try again.")
                    response = HttpResponse("")
                    response["HX-Trigger"] = json.dumps({
                        "vote-auth-unavailable": {"message": "Could not vote anonymously. Please try again."}
                    })
                    return response
            else:
                request.session["post_login_partial"] = "vote/index.html#post_login"
                response = show_modal(
                    request,
                    "login/index.html#modal",
                    {"allow_anonymous": True},
                )
                response["HX-Trigger"] = "auth-required"
                return response

        # Predictions store sound IDs rather than database relations. Lock all
        # currently referenced sounds in a deterministic order so a concurrent
        # deletion cannot invalidate them between validation and vote creation.
        prediction_layers = list(player.playing.layers)
        prediction_sound_ids = sorted(
            {layer.sound_id for layer in prediction_layers}
        )
        locked_sound_ids = set(
            Sound.objects.for_player(player).select_for_update()
            .filter(pk__in=prediction_sound_ids)
            .order_by("pk")
            .values_list("pk", flat=True)
        )

        # Vote on the room's actual mix. Its public carousel deliberately
        # omits private layers, even for a signed-in operator.
        needs_activation = (
            player.sleeping or not prediction_layers
            or len(locked_sound_ids) != len(prediction_sound_ids)
        )

        if needs_activation or activation_requested:
            # Let the configured algorithm own its locking, selection and
            # persistence after this inspection transaction releases the row.
            # Explicit activation is delegated even when playback looks valid:
            # only the selected policy knows whether a settings change makes
            # that mix stale or whether it should simply be retained.
            should_awaken = True
            # The tap stays deliberately un-voted: silence, and a mix that is
            # being repaired, are both things nobody can hold an opinion about.
            # But the person holding the phone is in the room, so name them for
            # the policy so it can read their saved-sound tags instead of
            # treating the room as empty and choosing the Player Program's
            # baseline-or-silence fallback. Look them up without creating
            # anything: a listener we have never seen has no saved sounds, so
            # they would add no evidence anyway. Their visit is recorded only
            # once the player has woken, so it cannot shape this wake-up.
            awaken_listener = Listener.objects.filter(user=request.user).first()
        else:
            listener = record_listener_presence(player, request.user)
            seconds_left = get_throttle_seconds_left(listener)
            if seconds_left > 0:
                response = HttpResponse("")
                response["HX-Trigger"] = json.dumps(
                    {"vote-throttled": {"seconds_left": seconds_left}}
                )
                return response

            layers = [
                (layer.sound_id, layer.sound_gain) for layer in player.playing.layers
            ]
            cosound = Cosound.get_or_create_from_layers(layers)
            exposure, attribution_quality = resolve_vote_attribution(player)
            Vote.objects.create(
                voter=listener,
                player=player,
                cosound=cosound,
                pleasant=int(pleasant),
                section=context.get("section") or "",
                exposure=exposure,
                attribution_quality=attribution_quality,
            )

            response = HttpResponse("")
            response["HX-Trigger"] = json.dumps(
                {
                    "vote-success": {
                        "seconds_left": get_throttle_seconds_left(listener),
                    }
                }
            )

    if should_awaken:
        prediction = Algorithm.awaken(player, listener=awaken_listener)
        # The manager can also take control before the predictor locks and
        # refreshes this player. In that case keep the same disabled state.
        if wake_disabled(player):
            return _wake_disabled_response(player)
        # The algorithm refreshes the player after choosing or retaining a
        # mix. A held mix may have no public layer at all.
        rendered_layers = (
            serialize_player_for_carousel(player, request.user, choice)
            if prediction is not None else []
        )
        if prediction is None and player.program.collection.published().exists():
            return _activation_unavailable("The algorithm could not select a playable mix. Please try again.")
        if prediction is None or (activation_requested and not rendered_layers):
            return _activation_unavailable("This room has no sounds available yet.")

        listener = record_listener_presence(player, request.user)
        seconds_left = get_throttle_seconds_left(listener)
        if activation_requested:
            query = {"player": vote_key(player), "choice": choice}
            if context["section"]:
                query["section"] = context["section"]
            response = render(request, "vote/index.html#active_card", {
                "layers": rendered_layers,
                "sleeping": False,
                "throttle_seconds_left": seconds_left,
                "vote_query": urlencode(query),
            })
            response["HX-Retarget"] = "[data-vote-display] > #deck"
            response["HX-Reswap"] = "innerHTML"
        else:
            # A vote submitted after the room fell asleep already has an
            # active card. Only refresh its layers and existing cooldown.
            response = HttpResponse("")
        response["HX-Trigger"] = json.dumps(
            {"player-activated": {"layers": rendered_layers, "seconds_left": seconds_left}}
        )

    return response
