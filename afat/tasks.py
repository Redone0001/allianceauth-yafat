"""
Tasks
"""

# Standard Library
from datetime import datetime, timedelta
from http import HTTPStatus

# Third Party
import kombu
from celery import group, shared_task
from eve_sde.models import ItemType, SolarSystem

# Django
from django.db import transaction
from django.utils import timezone

# Alliance Auth
from allianceauth.eveonline.models import EveCharacter
from allianceauth.services.hooks import get_extension_logger
from allianceauth.services.tasks import QueueOnce
from esi.exceptions import HTTPClientError
from esi.models import Token

# Alliance Auth AFAT
from afat.helper.fatlinks import close_esi_fleet
from afat.helper.tracking import (
    record_fat_leave,
    record_fat_observation,
    record_fleet_roster,
)
from afat.models import (
    EsiFleetAutoTracking,
    Fat,
    FatLink,
    FatTrackingEvent,
    Log,
    Setting,
    get_hash_on_save,
)
from afat.providers.applogger import AppLogger
from afat.providers.esi import ESIHandler, esi
from afat.utils import get_or_create_character

logger = AppLogger(my_logger=get_extension_logger(name=__name__))

ESI_ERROR_LIMIT = 50
ESI_TIMEOUT_ONCE_ERROR_LIMIT_REACHED = 60
ESI_MAX_RETRIES = 3
ESI_MAX_ERROR_COUNT = 3
ESI_ERROR_GRACE_TIME = 75
ESI_ERROR_FIELDS = ("last_esi_error", "last_esi_error_time", "esi_error_count")

TASK_TIME_LIMIT = 120  # Stop after 2 minutes

# Params for all tasks
TASK_DEFAULT_KWARGS = {"time_limit": TASK_TIME_LIMIT, "max_retries": ESI_MAX_RETRIES}


@shared_task(
    **TASK_DEFAULT_KWARGS,
    base=QueueOnce,
    once={"keys": ("data_list", "data_source", "fatlink_hash"), "graceful": True},
)
def process_fats(
    data_list, data_source: str, fatlink_hash: str, observed: datetime | None = None
) -> None:
    """
    Process FAT link data

    :param data_list:
    :type data_list:
    :param data_source:
    :type data_source:
    :param fatlink_hash:
    :type fatlink_hash:
    :param observed: When the roster was fetched.
    :type observed:
    :return:
    :rtype:
    """

    data_list = list(data_list)

    if data_source == "esi":
        _record_esi_roster(
            data_list=data_list,
            fatlink_hash=fatlink_hash,
            observed=observed or timezone.now(),
        )

        logger.info(
            msg=(
                f'Valid fleet for FAT link hash "{fatlink_hash}" found '
                "registered via ESI, checking for new pilots"
            )
        )

        my_tasks = [
            process_character.si(
                character_id=char["character_id"],
                solar_system_id=char["solar_system_id"],
                ship_type_id=char["ship_type_id"],
                fatlink_hash=fatlink_hash,
            )
            for char in data_list
        ]

        if my_tasks:
            logger.debug(
                "Creating group of tasks for %s characters and adding them to the queue",
                len(my_tasks),
            )

            try:
                group(my_tasks).delay()
            except kombu.exceptions.EncodeError:
                logger.debug(
                    msg=(
                        "No changes to the current fleet rooster, nothing to add to the queue"
                    )
                )
    else:
        logger.warning(
            msg=(
                f'Unknown data source "{data_source}" for FAT link hash "{fatlink_hash}"'
            )
        )


def _record_esi_roster(data_list, fatlink_hash: str, observed: datetime) -> None:
    """Record pilots seen together and mark pilots missing from this roster as left."""

    try:
        link = FatLink.objects.get(hash=fatlink_hash)
    except FatLink.DoesNotExist:
        logger.warning(
            f'FAT link with hash "{fatlink_hash}" does not exist, skipping roster recording'
        )

        return

    current_character_ids = {char["character_id"] for char in data_list}
    record_fleet_roster(link, current_character_ids, observed)
    existing_fats = (
        Fat.objects.select_related_default()
        .filter(fatlink=link)
        .prefetch_related("tracking_events")
    )

    for fat in existing_fats:
        latest_event = fat.tracking_events.order_by("-observed", "-pk").first()
        is_active = (
            latest_event is None
            or latest_event.event != FatTrackingEvent.Event.LEAVE
        )

        if fat.character.character_id not in current_character_ids and is_active:
            event = record_fat_leave(
                fat=fat, source=FatTrackingEvent.Source.ESI
            )

            if event:
                logger.info(
                    f"Pilot {fat.character} left FAT link "
                    f'"{fatlink_hash}" (FAT ID {fat.pk})'
                )


@shared_task
def process_character(
    character_id: int, solar_system_id: int, ship_type_id: int, fatlink_hash: str
) -> None:
    """
    Process character

    :param character_id:
    :param solar_system_id:
    :param ship_type_id:
    :param fatlink_hash:
    :return:
    """

    try:
        link = FatLink.objects.get(hash=fatlink_hash)
    except FatLink.DoesNotExist:
        logger.warning(
            f'FAT link with hash "{fatlink_hash}" does not exist, skipping character {character_id}'
        )

        return

    character = get_or_create_character(character_id=character_id)
    solar_system = SolarSystem.objects.get(id=solar_system_id)
    ship = ItemType.objects.get(id=ship_type_id)

    logger.debug(
        f"Processing character {character} in {solar_system.name} flying a {ship.name} "
        f"for FAT link with hash {fatlink_hash}"
    )

    result = record_fat_observation(
        fatlink=link,
        character=character,
        solar_system=solar_system,
        ship=ship,
        source=FatTrackingEvent.Source.ESI,
    )
    fat = result.fat

    if result.created:
        logger.info(
            f"New Pilot: Adding {character} in {solar_system.name} flying "
            f'a {ship.name} to FAT link "{fatlink_hash}" (FAT ID {fat.pk})'
        )
    elif result.event:
        logger.info(
            f"Tracking update: {character} in {solar_system.name} flying "
            f'a {ship.name} for FAT link "{fatlink_hash}" '
            f"({result.event.get_event_display()})"
        )
    else:
        logger.debug(
            f"Pilot {character} already registered for FAT link {fatlink_hash} "
            f"with FAT ID {fat.pk}"
        )


def _esi_fatlinks_error_handling(error_key: FatLink.EsiError, fatlink: FatLink) -> None:
    """
    ESI error handling

    :param error_key:
    :type error_key:
    :param fatlink:
    :type fatlink:
    :return:
    :rtype:
    """

    time_now = timezone.now()
    grace_period = time_now - timedelta(seconds=ESI_ERROR_GRACE_TIME)

    same_recent_error = (
        fatlink.last_esi_error == error_key
        and fatlink.last_esi_error_time is not None
        and fatlink.last_esi_error_time >= grace_period
    )

    if same_recent_error and fatlink.esi_error_count >= ESI_MAX_ERROR_COUNT:
        close_esi_fleet(fatlink=fatlink, reason=error_key.label)

        return

    fatlink.esi_error_count = fatlink.esi_error_count + 1 if same_recent_error else 1
    fatlink.last_esi_error = error_key
    fatlink.last_esi_error_time = time_now
    fatlink.save(update_fields=ESI_ERROR_FIELDS)

    logger.info(
        msg=(
            f'FAT link "{fatlink.hash}" Error: "{error_key.label}" '
            f"({fatlink.esi_error_count} of {ESI_MAX_ERROR_COUNT})."
        )
    )


def _check_for_esi_fleet(fatlink: FatLink) -> dict | None:
    """
    Check if there is a fleet for this FAT link registered on ESI

    :param fatlink:
    :type fatlink:
    :return:
    :rtype:
    """

    required_scopes = ["esi-fleets.read_fleet.v1"]

    fleet_commander_id = fatlink.character.character_id
    try:
        esi_token = Token.get_token(
            character_id=fleet_commander_id, scopes=required_scopes
        )
        if not esi_token:
            logger.warning(
                'No ESI fleet token for %s while polling FAT link "%s"',
                fatlink.character,
                fatlink.hash,
            )

            return None

        operation = esi.client.Fleets.GetCharactersCharacterIdFleet(
            character_id=fleet_commander_id, token=esi_token
        )
        fleet_from_esi = ESIHandler.result(
            operation=operation, use_etag=False, raise_client_errors=True
        )
    except HTTPClientError as ex:
        if ex.status_code == HTTPStatus.NOT_FOUND:
            _esi_fatlinks_error_handling(
                error_key=FatLink.EsiError.NOT_IN_FLEET, fatlink=fatlink
            )
        else:
            logger.warning(
                'Could not check ESI fleet for FAT link "%s": %s', fatlink.hash, ex
            )

        return None
    except Exception as ex:  # pylint: disable=broad-exception-caught
        logger.warning(
            'Could not check ESI fleet for FAT link "%s": %s', fatlink.hash, ex
        )

        return None

    if fleet_from_esi is None:
        logger.debug('No ESI fleet data for FAT link "%s"', fatlink.hash)

        return None

    if fatlink.esi_fleet_id != fleet_from_esi.fleet_id:
        logger.debug(
            'FAT link "%s" tracks fleet %s, but %s is in fleet %s',
            fatlink.hash,
            fatlink.esi_fleet_id,
            fatlink.character,
            fleet_from_esi.fleet_id,
        )
        _esi_fatlinks_error_handling(
            error_key=FatLink.EsiError.FC_WRONG_FLEET, fatlink=fatlink
        )

        return None

    return {"fleet": fleet_from_esi, "token": esi_token}


@shared_task()
def _process_esi_fatlink(fatlink: FatLink) -> None:
    """
    Processing ESI FAT link

    :param fatlink:
    :type fatlink:
    :return:
    :rtype:
    """

    logger.info(msg=f'Processing ESI FAT link with hash "{fatlink.hash}"')

    profile = getattr(fatlink.creator, "profile", None)
    if not profile or not profile.main_character or fatlink.character_id is None:
        close_esi_fleet(fatlink=fatlink, reason="No FAT link creator available.")

        return

    # Check if there is a fleet
    esi_fleet = _check_for_esi_fleet(fatlink=fatlink)

    if not esi_fleet:
        return

    try:
        operation = esi.client.Fleets.GetFleetsFleetIdMembers(
            fleet_id=esi_fleet["fleet"].fleet_id,
            token=esi_fleet["token"],
        )
        roster = ESIHandler.fleet_roster(operation)
    except HTTPClientError as ex:
        if ex.status_code == HTTPStatus.FORBIDDEN:
            _esi_fatlinks_error_handling(
                error_key=FatLink.EsiError.NOT_FLEETBOSS, fatlink=fatlink
            )
        elif ex.status_code == HTTPStatus.NOT_FOUND:
            _esi_fatlinks_error_handling(
                error_key=FatLink.EsiError.NO_FLEET, fatlink=fatlink
            )
        else:
            logger.warning(
                'Could not fetch ESI roster for FAT link "%s": %s', fatlink.hash, ex
            )

        return
    except Exception as ex:  # pylint: disable=broad-exception-caught
        logger.warning(
            'Could not fetch ESI roster for FAT link "%s": %s', fatlink.hash, ex
        )

        return

    if roster is None:
        logger.debug('No ESI roster data for FAT link "%s"', fatlink.hash)

        return

    observed = timezone.now()
    if fatlink.esi_error_count or fatlink.last_esi_error or fatlink.last_esi_error_time:
        fatlink.esi_error_count = 0
        fatlink.last_esi_error = ""
        fatlink.last_esi_error_time = None
        fatlink.save(update_fields=ESI_ERROR_FIELDS)

    logger.debug(
        msg=f'Processing fleet members for ESI FAT link with hash "{fatlink.hash}"'
    )

    process_fats.delay(
        data_list=roster,
        data_source="esi",
        fatlink_hash=fatlink.hash,
        observed=observed,
    )


def _auto_detect_esi_fatlink(auto_tracking: EsiFleetAutoTracking) -> FatLink | None:
    """
    Automatically create an ESI FAT link for an opted-in fleet boss.

    :param auto_tracking:
    :type auto_tracking:
    :return:
    :rtype:
    """

    required_scopes = ["esi-fleets.read_fleet.v1"]
    character = auto_tracking.character

    try:
        esi_token = Token.get_token(
            character_id=character.character_id, scopes=required_scopes
        )
        if not esi_token:
            logger.debug("No ESI fleet token for automatic tracking on %s", character)

            return None

        operation = esi.client.Fleets.GetCharactersCharacterIdFleet(
            character_id=character.character_id, token=esi_token
        )
        fleet_from_esi = ESIHandler.result(
            operation=operation, use_etag=False, raise_client_errors=True
        )
    except HTTPClientError as ex:
        if ex.status_code != HTTPStatus.NOT_FOUND:
            logger.debug("Could not auto-detect ESI fleet for %s: %s", character, ex)

        return None
    except Exception as ex:  # pylint: disable=broad-exception-caught
        logger.debug("Could not auto-detect ESI fleet for %s: %s", character, ex)

        return None

    if fleet_from_esi is None:
        logger.debug("No ESI fleet found for automatic tracking on %s", character)

        return None

    fleet_id = fleet_from_esi.fleet_id
    existing_fleet_links = FatLink.objects.filter(
        is_esilink=True, esi_fleet_id=fleet_id
    )
    if existing_fleet_links.exists():
        logger.debug(
            "Auto-detected fleet %s for %s is already tracked",
            fleet_id,
            character,
        )

        return None

    try:
        operation = esi.client.Fleets.GetFleetsFleetIdMembers(
            fleet_id=fleet_id, token=esi_token
        )
        roster = ESIHandler.fleet_roster(operation)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        logger.debug(
            "Could not read roster for auto-detected fleet %s for %s: %s",
            fleet_id,
            character,
            ex,
        )

        return None

    if roster is None:
        logger.debug(
            "No ESI roster for auto-detected fleet %s for %s", fleet_id, character
        )

        return None

    now = timezone.now()
    fleet_name = (
        f"Auto ESI Fleet - {character.character_name} - "
        f"{timezone.localtime(now).strftime('%Y-%m-%d %H:%M')}"
    )
    with transaction.atomic():
        # Serialize manual and automatic registrations for the same FC.
        EveCharacter.objects.select_for_update().get(pk=character.pk)
        if existing_fleet_links.exists():
            return None

        fatlink = FatLink.objects.create(
            created=now,
            fleet=fleet_name,
            creator=auto_tracking.user,
            character=character,
            hash=get_hash_on_save(),
            is_esilink=True,
            is_registered_on_esi=True,
            esi_fleet_id=fleet_id,
        )

        Log.objects.create(
            user=auto_tracking.user,
            log_event=Log.Event.CREATE_FATLINK,
            log_text=(
                f'Automatically created ESI FAT link "{fleet_name}" '
                f"for {character.character_name}"
            ),
            fatlink_hash=fatlink.hash,
        )

        open_fleets_for_character = FatLink.objects.filter(
            character=character, is_esilink=True, is_registered_on_esi=True
        ).exclude(pk=fatlink.pk)
        for open_fleet in open_fleets_for_character:
            close_esi_fleet(
                fatlink=open_fleet,
                reason=(
                    "FC has opened a new automatically detected fleet "
                    f"with {character.character_name}"
                ),
            )

        transaction.on_commit(
            lambda: process_fats.delay(
                data_list=roster,
                data_source="esi",
                fatlink_hash=fatlink.hash,
                observed=now,
            ),
            robust=True,
        )

    logger.info(
        msg=(
            f'Automatically created ESI FAT link "{fatlink.hash}" '
            f"for fleet {fleet_id} from {character}"
        )
    )

    return fatlink


@shared_task(**{**TASK_DEFAULT_KWARGS, "base": QueueOnce})
def auto_detect_esi_fatlinks() -> None:
    """
    Check opted-in characters for newly opened ESI fleets.

    :return:
    :rtype:
    """

    auto_tracking_settings = (
        EsiFleetAutoTracking.objects.select_related(
            "character", "user", "user__profile__main_character"
        )
        .filter(is_enabled=True)
        .distinct()
    )

    for auto_tracking in auto_tracking_settings:
        try:
            _auto_detect_esi_fatlink(auto_tracking=auto_tracking)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception(
                "Could not process automatic ESI tracking for %s", auto_tracking
            )


@shared_task(**{**TASK_DEFAULT_KWARGS, "base": QueueOnce})
def update_esi_fatlinks() -> None:
    """
    Checking ESI fat links for changes
    """

    esi_fatlinks = (
        FatLink.objects.select_related_default()
        .filter(is_esilink=True, is_registered_on_esi=True)
        .distinct()
    )

    if esi_fatlinks.exists():
        logger.debug(msg=f"Found {len(esi_fatlinks)} ESI FAT links to process")
        logger.debug("ESI FAT Links: %s", esi_fatlinks)

        for fatlink in esi_fatlinks:
            try:
                _process_esi_fatlink(fatlink=fatlink)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception('Could not process ESI FAT link "%s"', fatlink.hash)
    else:
        logger.debug(msg="No ESI FAT links to process")


@shared_task
def logrotate():
    """
    Remove logs older than AFAT_DEFAULT_LOG_DURATION

    :return:
    :rtype:
    """

    logger.info(
        msg=f"Cleaning up logs older than {Setting.get_setting(Setting.Field.DEFAULT_LOG_DURATION)} days"
    )

    Log.objects.filter(
        log_time__lte=timezone.now()
        - timedelta(days=Setting.get_setting(Setting.Field.DEFAULT_LOG_DURATION))
    ).delete()
