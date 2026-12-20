# Standard Library
from http import HTTPStatus
from unittest.mock import Mock

# Third Party
# Eve SDE
from eve_sde.models import ItemType, SolarSystem

# Django
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

# Alliance Auth
from allianceauth.eveonline.models import EveCharacter

# Alliance Auth AFAT
from afat.helper.participation import alliance_participation
from afat.helper.tracking import record_fleet_roster
from afat.models import Fat, FatLink, Setting
from afat.tests import BaseTestCase
from afat.tests.fixtures.utils import (
    add_character_to_user,
    create_user_from_evecharacter,
)
from afat.views.dashboard import overview

MODULE_PATH = "afat.views.dashboard"


def response_content_to_str(response) -> str:
    return response.content.decode(response.charset)


class TestDashboard(BaseTestCase):
    """
    Test the dashboard view
    """

    @classmethod
    def setUpClass(cls):
        """
        Setup the test class

        :return:
        :rtype:
        """

        super().setUpClass()

        cls.factory = RequestFactory()

        cls.character_1001 = EveCharacter.objects.get(character_id=1001)
        cls.character_1002 = EveCharacter.objects.get(character_id=1002)
        cls.character_1101 = EveCharacter.objects.get(character_id=1101)

        cls.user, _ = create_user_from_evecharacter(
            character_id=cls.character_1001.character_id,
            permissions=["afat.basic_access"],
        )

        add_character_to_user(user=cls.user, character=cls.character_1101)

        create_user_from_evecharacter(character_id=cls.character_1002.character_id)

        cls.afat_link = FatLink.objects.create(
            fleet="Demo Fleet",
            hash="123",
            creator=cls.user,
            character=cls.character_1001,
        )
        # Ensure we have at least one SDE SolarSystem and ItemType available for FAT records
        solar_system, _ = SolarSystem.objects.get_or_create(
            id=30000142, defaults={"name": "Test System"}
        )
        ship, _ = ItemType.objects.get_or_create(
            id=1, defaults={"name": "Test Ship", "published": 1}
        )

        cls.default_solar_system = solar_system
        cls.default_ship = ship

    def _page_overview_request(self, user):
        """
        Make a request to the overview page as the given user.

        :param user:
        :type user:
        :return:
        :rtype:
        """

        request = self.factory.get(path=reverse(viewname="afat:dashboard"))
        request.user = user

        middleware = SessionMiddleware(get_response=Mock())
        middleware.process_request(request=request)

        return overview(request)

    def test_should_only_show_my_chars_and_only_those_with_fat_links(self):
        """
        Test that the overview page only shows the characters of the user that have FAT links.

        :return:
        :rtype:
        """

        Fat.objects.create(
            character=self.character_1101,
            fatlink=self.afat_link,
            solar_system=self.default_solar_system,
            ship=self.default_ship,
        )
        Fat.objects.create(
            character=self.character_1002,
            fatlink=self.afat_link,
            solar_system=self.default_solar_system,
            ship=self.default_ship,
        )

        response = self._page_overview_request(user=self.user)

        content = response_content_to_str(response=response)

        self.assertEqual(first=response.status_code, second=HTTPStatus.OK)
        self.assertIn(
            member=f'<span class="d-block" id="afat-eve-character-id-{self.character_1101.character_id}">{self.character_1101.character_name}</span>',
            container=content,
        )
        self.assertNotIn(
            member=f'<span class="d-block" id="afat-eve-character-id-{self.character_1001.character_id}">{self.character_1001.character_name}</span>',
            container=content,
        )
        self.assertNotIn(
            member=f'<span class="d-block" id="afat-eve-character-id-{self.character_1002.character_id}">{self.character_1002.character_name}</span>',
            container=content,
        )

    def test_ajax_recent_get_fats_by_character_should_only_show_my_fatlinks(self):
        """
        Test that the ajax call only returns the FATs for the given character if the user has access to the character.

        :return:
        :rtype:
        """

        Fat.objects.create(
            character=self.character_1101,
            fatlink=self.afat_link,
            solar_system=self.default_solar_system,
            ship=self.default_ship,
        )
        Fat.objects.create(
            character=self.character_1002,
            fatlink=self.afat_link,
            solar_system=self.default_solar_system,
            ship=self.default_ship,
        )

        self.client.force_login(user=self.user)

        response_correct_char = self.client.get(
            path=reverse(
                viewname="afat:dashboard_ajax_get_recent_fats_by_character",
                kwargs={"charid": self.character_1101.character_id},
            )
        )

        response_wrong_char = self.client.get(
            path=reverse(
                viewname="afat:dashboard_ajax_get_recent_fats_by_character",
                kwargs={"charid": self.character_1002.character_id},
            )
        )

        self.assertEqual(first=response_correct_char.status_code, second=HTTPStatus.OK)
        self.assertNotEqual(first=response_correct_char.json(), second=[])

        self.assertEqual(first=response_wrong_char.status_code, second=HTTPStatus.OK)
        self.assertEqual(first=response_wrong_char.json(), second=[])


class TestAllianceDashboard(BaseTestCase):
    """Alliance access, per-main totals and shared dashboard eligibility."""

    @classmethod
    def setUpTestData(cls):
        cls.viewer, _ = create_user_from_evecharacter(
            1001, permissions=["afat.basic_access", "afat.alliance_dashboard"]
        )
        cls.alt = EveCharacter.objects.get(character_id=1002)
        add_character_to_user(cls.viewer, cls.alt)
        cls.manager, _ = create_user_from_evecharacter(
            1003,
            permissions=[
                "afat.basic_access",
                "afat.manage_afat",
                "afat.stats_corporation_other",
            ],
        )
        create_user_from_evecharacter(1004)  # Alliance main without FATs
        create_user_from_evecharacter(1101)  # Another alliance
        cls.small = FatLink.objects.create(
            fleet="Small fleet", hash="small", creator=cls.viewer
        )
        cls.large = FatLink.objects.create(
            fleet="Large fleet", hash="large", creator=cls.viewer
        )
        for link, ids in (
            (cls.small, [1001, 1002, 1003]),
            (cls.large, [1001, 1003, 1005, 1101, 1102]),
        ):
            for character in EveCharacter.objects.filter(character_id__in=ids):
                Fat.objects.create(fatlink=link, character=character)
        cls.url = reverse("afat:alliance_dashboard")

    def test_requires_new_permission_for_page_and_navigation(self):
        self.assertEqual(self.client.get(self.url).status_code, HTTPStatus.FOUND)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(self.url).status_code, HTTPStatus.FOUND)
        self.assertNotContains(self.client.get(reverse("afat:dashboard")), self.url)
        self.client.force_login(self.viewer)
        self.assertContains(self.client.get(reverse("afat:dashboard")), self.url)

    def test_totals_include_separate_joins_and_only_current_alliance_mains(self):
        # The main and alt earned credit on the same link at different times.
        record_fleet_roster(self.small, [1001, 1003], timezone.now())
        record_fleet_roster(self.small, [1002, 1003], timezone.now())
        self.client.force_login(self.viewer)
        response = self.client.get(self.url, {"alliance_id": 3101})
        self.assertContains(response, "Wayne Enterprises")
        self.assertContains(response, "Wayne Food")
        self.assertNotContains(response, "Lex Luther")
        self.assertEqual(response.context["total_fats"], 5)
        self.assertEqual(
            [
                (m.main_character.character_id, m.total_fats, m.max_characters)
                for m in response.context["members"]
            ],
            [(1001, 3, 2), (1003, 2, 1), (1004, 0, 0)],
        )

    def test_no_alliance_does_not_expose_unaffiliated_mains(self):
        viewer, _ = create_user_from_evecharacter(
            1102, permissions=["afat.basic_access", "afat.alliance_dashboard"]
        )
        create_user_from_evecharacter(1103)
        self.client.force_login(viewer)
        response = self.client.get(self.url)
        self.assertContains(response, "must belong to an alliance")
        self.assertNotContains(response, "Floyd Lawton")

    def test_minimum_counts_whole_fleet_and_includes_exact_boundary(self):
        settings = Setting.get_solo()
        self.assertEqual(settings.minimum_fleet_participants, 1)
        settings.minimum_fleet_participants = 5
        settings.save()
        self.client.force_login(self.viewer)
        response = self.client.get(self.url)
        self.assertContains(response, "At least 5 characters")
        self.assertEqual(response.context["total_fats"], 2)
        with self.assertNumQueries(1):
            self.assertEqual(
                [
                    (m.main_character.character_id, m.total_fats, m.max_characters)
                    for m in alliance_participation(3001, minimum=5)
                ],
                [(1001, 1, 1), (1003, 1, 1), (1004, 0, 0)],
            )

    def test_recent_activity_filters_tabs_and_both_feeds_and_keeps_raw_fats(self):
        settings = Setting.get_solo()
        settings.minimum_fleet_participants = 5
        settings.save()
        self.client.force_login(self.viewer)
        dashboard = self.client.get(reverse("afat:dashboard"))
        self.assertContains(dashboard, "afat-eve-character-id-1001")
        self.assertNotContains(dashboard, "afat-eve-character-id-1002")
        links_url = reverse("afat:dashboard_ajax_get_recent_fatlinks")
        fats_url = reverse(
            "afat:dashboard_ajax_get_recent_fats_by_character", args=[1001]
        )
        for url in (links_url, fats_url):
            rows = self.client.get(url).json()
            self.assertEqual([row["fleet_name"] for row in rows], ["Large fleet"])

        self.client.force_login(self.manager)
        details_url = reverse("afat:fatlinks_ajax_get_fats_by_fatlink", args=["small"])
        self.assertEqual(len(self.client.get(details_url).json()), 3)
        settings.minimum_fleet_participants = 1
        settings.save()
        self.assertEqual(len(self.client.get(links_url).json()), 2)
