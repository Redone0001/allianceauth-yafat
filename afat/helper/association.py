"""
Helper functions for association between Auth user and EveCharacter
"""

# Django
from django.db.models import QuerySet

# Alliance Auth
from allianceauth.authentication.models import User
from allianceauth.eveonline.models import EveCharacter

# Alliance Auth AFAT
from afat.helper.participation import fleet_size_filter


def get_all_characters_with_fats_from_user(user: User) -> QuerySet[EveCharacter]:
    """
    Get all characters from a user

    :param user: The user
    :type user: User
    :return: A queryset of EveCharacter objects
    :rtype: QuerySet[EveCharacter]
    """

    return (
        EveCharacter.objects.select_related("character_ownership")
        .filter(
            fleet_size_filter("afat_fats__fatlink_id"),
            character_ownership__user=user,
            afat_fats__isnull=False,
        )
        .order_by("-userprofile", "character_name")
        .distinct()
    )
