"""
Test cases for the smart filter model.
"""

# Standard Library
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

# Django
from django.contrib.auth.models import User as BaseAuthUser
from django.db.models.signals import pre_save
from django.utils import timezone as django_timezone

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership, User
from allianceauth.authentication.signals import assign_state_on_active_change
from allianceauth.eveonline.models import EveCharacter

# Alliance Auth AFAT
from afat.models import Fat, FatLink, FatTrackingEvent, FleetCoattendanceFilter
from afat.models.smart_filter import BaseFilter, FatsInTimeFilter, _get_threshold_date
from afat.tasks import process_fats
from afat.tests import BaseTestCase
from afat.tests.fixtures.utils import (
    add_character_to_user,
    create_user_from_evecharacter,
)

class TestBaseFilter(BaseTestCase):
    """
    Test cases for the BaseFilter class.
    """

    def test_str_returns_name_and_description(self):
        """
        Test that the str method returns the correct string and description.

        :return:
        :rtype:
        """

        obj = type("Dummy", (), {"name": "MyFilter", "description": "Does things"})()

        self.assertEqual(BaseFilter.__str__(obj), "MyFilter: Does things")

    def test_process_filter_raises_not_implemented(self):
        """
        Test that the process_filter method raises an NotImplementedError.

        :return:
        :rtype:
        """

        obj = type("Dummy", (), {})()

        with self.assertRaises(NotImplementedError):
            BaseFilter.process_filter(obj, None)

    def test_audit_filter_raises_not_implemented(self):
        """
        Test that the audit_filter method raises an NotImplementedError.

        :return:
        :rtype:
        """

        obj = type("Dummy", (), {})()

        with self.assertRaises(NotImplementedError):
            BaseFilter.audit_filter(obj, [])


class TestGetThresholdDate(BaseTestCase):
    """
    Test cases for the _get_threshold_date function.
    """

    def test_returns_correct_threshold_date_for_positive_days(self):
        """
        Test that the function returns the correct threshold date for positive days.

        :return:
        :rtype:
        """

        days = 10
        expected_date = datetime.now(timezone.utc) - timedelta(days=days)
        result = _get_threshold_date(days)

        self.assertAlmostEqual(result, expected_date, delta=timedelta(seconds=1))

    def test_returns_correct_threshold_date_for_zero_days(self):
        """
        Test that the function returns the correct threshold date for zero days.

        :return:
        :rtype:
        """

        days = 0
        expected_date = datetime.now(timezone.utc)
        result = _get_threshold_date(days)

        self.assertAlmostEqual(result, expected_date, delta=timedelta(seconds=1))


class TestFatsInTimeFilter(BaseTestCase):
    """
    Test cases for the FatsInTimeFilter class.
    """

    @patch("afat.models.smart_filter._get_threshold_date")
    @patch("afat.models.smart_filter.Fat.objects.filter")
    def test_returns_true_when_user_meets_fats_needed(
        self, mock_fat_filter, mock_get_threshold_date
    ):
        """
        Test that the process_filter method returns True when the user meets the fats needed.

        :param mock_fat_filter:
        :type mock_fat_filter:
        :param mock_get_threshold_date:
        :type mock_get_threshold_date:
        :return:
        :rtype:
        """

        mock_get_threshold_date.return_value = datetime.now(timezone.utc) - timedelta(
            days=30
        )
        mock_fat_filter.return_value.count.return_value = 10
        user = User.objects.create(username="testuser")  # Save the user to the database
        filter_instance = FatsInTimeFilter(days=30, fats_needed=10)
        filter_instance.save()  # Save the filter instance to the database

        self.assertTrue(filter_instance.process_filter(user))

    @patch("afat.models.smart_filter._get_threshold_date")
    @patch("afat.models.smart_filter.Fat.objects.filter")
    def test_returns_false_when_user_does_not_meet_fats_needed(
        self, mock_fat_filter, mock_get_threshold_date
    ):
        """
        Test that the process_filter method returns False when the user does not meet the fats needed.

        :param mock_fat_filter:
        :type mock_fat_filter:
        :param mock_get_threshold_date:
        :type mock_get_threshold_date:
        :return:
        :rtype:
        """

        mock_get_threshold_date.return_value = datetime.now(timezone.utc) - timedelta(
            days=30
        )
        mock_fat_filter.return_value.count.return_value = 5
        user = User.objects.create(username="testuser")  # Save the user to the database
        filter_instance = FatsInTimeFilter(days=30, fats_needed=10)
        filter_instance.save()  # Save the filter instance to the database

        self.assertFalse(filter_instance.process_filter(user))

    @patch("afat.models.smart_filter._get_threshold_date")
    @patch("afat.models.smart_filter.Fat.objects.filter")
    def test_returns_false_when_user_has_no_characters(
        self, mock_fat_filter, mock_get_threshold_date
    ):
        """
        Test that the process_filter method returns False when the user has no characters.

        :param mock_fat_filter:
        :type mock_fat_filter:
        :param mock_get_threshold_date:
        :type mock_get_threshold_date:
        :return:
        :rtype:
        """

        mock_get_threshold_date.return_value = datetime.now(timezone.utc) - timedelta(
            days=30
        )
        mock_fat_filter.side_effect = CharacterOwnership.DoesNotExist
        user = User.objects.create(username="testuser")  # Save the user to the database
        filter_instance = FatsInTimeFilter(days=30, fats_needed=10)
        filter_instance.save()  # Save the filter instance to the database

        self.assertFalse(filter_instance.process_filter(user))

    @patch("afat.models.smart_filter._get_threshold_date")
    @patch("afat.models.smart_filter.Fat.objects.filter")
    def test_returns_correct_audit_results_when_users_have_no_fats(
        self, mock_fat_filter, mock_get_threshold_date
    ):
        """
        Test that the audit_filter method returns the correct results when users have no fats.

        :param mock_fat_filter:
        :type mock_fat_filter:
        :param mock_get_threshold_date:
        :type mock_get_threshold_date:
        :return:
        :rtype:
        """

        mock_get_threshold_date.return_value = datetime.now(timezone.utc) - timedelta(
            days=30
        )

        mock_queryset = MagicMock()
        mock_queryset.select_related.return_value = mock_queryset
        mock_queryset.filter.return_value = mock_queryset
        mock_queryset.values_list.return_value = []
        mock_fat_filter.return_value = mock_queryset

        # Disconnect the core signal (registered on the base auth User) to avoid
        # triggering it during user creation. Use BaseAuthUser (django's
        # built-in User) as the sender because the core receiver was
        # registered against that class.
        pre_save.disconnect(assign_state_on_active_change, sender=BaseAuthUser)

        user1 = User.objects.create(pk=1, username="user1")
        user2 = User.objects.create(pk=2, username="user2")

        # Reconnect the signal after user creation
        pre_save.connect(assign_state_on_active_change, sender=BaseAuthUser)

        users = [user1, user2]
        filter_instance = FatsInTimeFilter(days=30, fats_needed=2)
        filter_instance.save()
        result = filter_instance.audit_filter(users)

        self.assertEqual(result[1]["message"], 0)
        self.assertFalse(result[1]["check"])
        self.assertEqual(result[2]["message"], 0)
        self.assertFalse(result[2]["check"])


class TestFleetCoattendanceFilter(BaseTestCase):
    """Test attendance counts using saved rosters and historical events."""

    @classmethod
    def setUpTestData(cls):
        cls.user, _ = create_user_from_evecharacter(1001)
        cls.other_user, _ = create_user_from_evecharacter(1003)
        cls.alt = EveCharacter.objects.get(character_id=1002)
        add_character_to_user(cls.user, cls.alt)
        cls.fleet = FatLink.objects.create(
            fleet="Fleet", hash="fleet", creator=cls.user
        )
        cls.other_fleet = FatLink.objects.create(
            fleet="Other fleet", hash="other-fleet", creator=cls.user
        )
        cls.filter = FleetCoattendanceFilter(days=7, characters_needed=2)

    @patch("afat.tasks.group")
    def test_counts_the_peak_per_user_and_expires_old_rosters(self, _group):
        now = django_timezone.now()
        earlier = now - timedelta(days=8)
        recent = now - timedelta(days=1)
        together = [1001, 1002, 1003, 1002]

        def observe(fleet, character_ids, observed):
            process_fats(
                [
                    {
                        "character_id": character_id,
                        "solar_system_id": 1,
                        "ship_type_id": 1,
                    }
                    for character_id in character_ids
                ],
                "esi",
                fleet.hash,
                observed=observed,
            )

        observe(self.fleet, together, earlier)
        observe(self.fleet, [1001], recent)
        observe(self.fleet, [1002], recent + timedelta(minutes=1))
        observe(self.other_fleet, [1002, 1003], recent)
        self.assertFalse(self.filter.process_filter(self.user))

        observe(self.fleet, reversed(together), recent)
        observe(self.fleet, together, earlier)
        with patch("afat.models.smart_filter.timezone.now", return_value=now):
            users = User.objects.filter(pk__in=[self.user.pk, self.other_user.pk])
            results = self.filter.audit_filter(users)
            self.assertEqual(results[self.user.pk], {"message": 2, "check": True})
            self.assertEqual(
                results[self.other_user.pk], {"message": 1, "check": False}
            )
            self.assertTrue(self.filter.process_filter(self.user))

        # Ownership is evaluated when applying the filter.
        CharacterOwnership.objects.filter(character=self.alt).update(
            user=self.other_user
        )
        self.assertTrue(self.filter.process_filter(self.other_user))
        self.assertFalse(self.filter.process_filter(self.user))

    def test_uses_historical_snapshot_events_and_ignores_fat_credits(self):
        now = django_timezone.now()
        main_fat = Fat.objects.create(
            fatlink=self.fleet, character=self.user.profile.main_character
        )
        alt_fat = Fat.objects.create(fatlink=self.fleet, character=self.alt)
        for fat in (main_fat, alt_fat):
            FatTrackingEvent.objects.create(
                fat=fat,
                observed=now,
                event=FatTrackingEvent.Event.JOIN,
                source=FatTrackingEvent.Source.CLICKABLE,
            )
        self.assertFalse(self.filter.process_filter(self.user))

        for fat in (main_fat, alt_fat):
            FatTrackingEvent.objects.create(
                fat=fat,
                observed=now,
                event=FatTrackingEvent.Event.SHIP_CHANGE,
                source=FatTrackingEvent.Source.SNAPSHOT,
            )
        self.assertTrue(self.filter.process_filter(self.user))
        self.assertEqual(
            self.filter.audit_filter([self.other_user])[self.other_user.pk],
            {"message": 0, "check": False},
        )
