"""Edit the algorithm policy assigned to a single managed player."""

import json

from django import forms
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_http_methods

from core.models import Player, PlayerProgram
from core.player_events import notify_players_changed
from core.predict import _program_audio

from .permissions import can_operate
from .views import dashboard_required, render_tab


PROGRAM_GROUPS = (
    ("Listener activity", (
        "algorithm_refresh_interval_seconds",
        "algorithm_active_listener_minutes",
        "algorithm_sleep_after_minutes",
    )),
    ("Mix selection", (
        "algorithm_min_layers", "algorithm_max_layers",
        "algorithm_minimum_hold_seconds", "algorithm_maximum_stay_seconds", "baseline",
    )),
    ("Consensus and exploration", (
        "algorithm_disagreement_penalty", "algorithm_exploration_probability",
        "algorithm_exploration_size",
    )),
)
PROGRAM_FIELDS = tuple(name for _, names in PROGRAM_GROUPS for name in names)
PLAYER_FIELDS = ("mix_transition_seconds", "state_refresh_interval_seconds")


def _style_fields(form):
    for field in form.fields.values():
        widget = field.widget
        widget.attrs["class"] = (
            "select mt-1 w-full" if isinstance(widget, forms.Select) else "input mt-1 w-full"
        )


class AlgorithmSettingsForm(forms.ModelForm):
    class Meta:
        model = PlayerProgram
        fields = PROGRAM_FIELDS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Match the predictor's candidates. Private uploads are operator-only
        # sounds, not valid baselines for an automatically selected room mix.
        self.fields["baseline"].queryset = _program_audio(self.instance).order_by("title", "pk")
        self.fields["baseline"].empty_label = "No baseline"
        _style_fields(self)


class PlayerTimingForm(forms.ModelForm):
    class Meta:
        model = Player
        fields = PLAYER_FIELDS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_fields(self)


def _version(player):
    program = player.program
    values = [
        player.pk, program.pk,
        [getattr(program, "baseline_id" if name == "baseline" else name) for name in PROGRAM_FIELDS],
        [getattr(player, name) for name in PLAYER_FIELDS],
    ]
    return salted_hmac("dashboard.algorithm", json.dumps(values), algorithm="sha256").hexdigest()


def _editor(request, player, *, program_form=None, timing_form=None, notice="", saved=False):
    if program_form is None:
        program_form = AlgorithmSettingsForm(instance=player.program)
    if timing_form is None:
        timing_form = PlayerTimingForm(instance=player)
    context = {
        "player": player,
        "groups": [
            (title, [program_form[name] for name in names])
            for title, names in PROGRAM_GROUPS
        ] + [("Playback timing", [timing_form[name] for name in PLAYER_FIELDS])],
        "program_form": program_form,
        "timing_form": timing_form,
        "version": _version(player),
        "notice": notice,
        "saved": saved,
    }
    if request.method == "POST" and request.htmx:
        # A save replaces only its editor, not the dashboard shell or
        # whichever tab might have been opened while the request ran.
        return render(request, "dashboard/algorithm.html", context)
    return render_tab(request, player, "algorithm", **{k: v for k, v in context.items() if k != "player"})


@dashboard_required
@require_http_methods(["GET", "POST"])
def algorithm_settings(request, player):
    if request.method == "GET":
        return _editor(request, player)

    with transaction.atomic():
        # Same player/program locking order used by the scheduler. OneToOne
        # makes the program exclusive to the room, even if its Post is shared.
        locked = get_object_or_404(
            Player.objects.select_for_update().select_related("manager", "program").defer("token"),
            pk=player.pk,
        )
        if not can_operate(request.user, locked):
            raise Http404
        # A relink or another operator/admin edit must not be overwritten by
        # a form loaded before it happened. Re-render the new values to review.
        if not constant_time_compare(_version(locked), request.POST.get("version", "")):
            return _editor(
                request, locked,
                notice="Settings changed elsewhere. Review the current values before saving.",
            )
        allowed = set(PROGRAM_FIELDS + PLAYER_FIELDS) | {"version", "csrfmiddlewaretoken"}
        if request.POST.keys() - allowed:
            return _editor(request, locked, notice="Only algorithm and playback timing fields can be changed.")

        draft = AlgorithmSettingsForm(request.POST, instance=locked.program)
        timing = PlayerTimingForm(request.POST, instance=locked)
        valid = draft.is_valid() & timing.is_valid()
        if not valid:
            # Binding a ModelForm mutates its instance. Make the response's
            # snapshot/version represent saved state, never rejected changes.
            locked.refresh_from_db()
            return _editor(
                request, locked, program_form=draft, timing_form=timing,
                notice="Check the highlighted fields. No settings were changed.",
            )
        program_fields = [name for name in PROGRAM_FIELDS if name in draft.changed_data]
        timing_fields = [name for name in PLAYER_FIELDS if name in timing.changed_data]
        if program_fields:
            draft.save(commit=False).save(update_fields=program_fields)
        if timing_fields:
            timing.save(commit=False).save(update_fields=timing_fields)
        elif program_fields:
            notify_players_changed([locked.pk], using=locked._state.db)
        locked.refresh_from_db()
    return _editor(request, locked, saved=True)
