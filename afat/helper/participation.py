"""Attendance queries shared by dashboards, statistics and smart filters."""

# Django
from django.db.models import Count, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce

# Alliance Auth
from allianceauth.authentication.models import UserProfile

# Alliance Auth AFAT
from afat.models.afat import Fat, Setting


def fleet_size_filter(
    link_field: str = "fatlink_id", *, minimum: int | None = None
) -> Q:
    """Count the whole fleet before restricting attendance to an owner or group."""
    if minimum is None:
        minimum = Setting.get_setting(Setting.Field.MINIMUM_FLEET_PARTICIPANTS)
    if minimum <= 1:
        return Q()

    # A character can have only one FAT per link, regardless of tracking events.
    links = (
        Fat.objects.values("fatlink_id")
        .annotate(participants=Count("pk"))
        .filter(participants__gte=minimum)
        .values("fatlink_id")
    )
    return Q(**{f"{link_field}__in": links})


def alliance_participation(alliance_id: int, minimum: int) -> QuerySet[UserProfile]:
    """Include every current main, even if none of its characters earned a FAT."""
    owner = "character__character_ownership__user_id"
    credits = Fat.objects.filter(
        fleet_size_filter(minimum=minimum),
        character__character_ownership__user_id=OuterRef("user_id"),
    )
    totals = credits.values(owner).annotate(total=Count("pk"))
    per_fleet = (
        credits.values("fatlink_id")
        .annotate(characters=Count("pk"))
        .order_by("-characters")
    )

    return (
        UserProfile.objects.filter(main_character__alliance_id=alliance_id)
        .select_related("main_character")
        .only(
            "main_character__character_id",
            "main_character__character_name",
            "main_character__corporation_name",
        )
        .annotate(
            total_fats=Coalesce(Subquery(totals.values("total")), 0),
            max_characters=Coalesce(Subquery(per_fleet.values("characters")[:1]), 0),
        )
        .order_by("-total_fats", "main_character__character_name")
    )
