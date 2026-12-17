"""Admin models with a cosound FK must not list or accept player-only mixes."""


class NonPrivateMixAdminMixin:
    def get_queryset(self, request):
        return super().get_queryset(request).exclude(cosound__layers__private_player__isnull=False)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        field = super().formfield_for_foreignkey(db_field, request, **kwargs)
        if db_field.name == "cosound":
            # Admin form fields do not inherit the autocomplete admin's queryset.
            field.queryset = field.queryset.exclude(layers__private_player__isnull=False)
        return field
