"""
Test our template tags
"""

# Django
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

# Alliance Auth AFAT
from afat.tests import BaseTestCase


@override_settings(
    STORAGES={
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        }
    },
)
class TestStaticBundles(SimpleTestCase):
    """Exercise the installed django-sri version with real AFAT assets."""

    @override_settings(USE_SRI=True, SRI_ALGORITHM="sha512")
    def test_bundles_include_integrity_and_keep_module_type(self):
        for bundle, asset in (
            ("afat-css", "css/afat.min.css"),
            ("afat-js", "javascript/afat.min.js"),
            ("afat-datalist-js", "javascript/afat-datalist.min.js"),
        ):
            with self.subTest(bundle=bundle):
                html = render_to_string(f"afat/bundles/{bundle}.html")
                self.assertIn(f"/afat/{asset}", html)
                self.assertIn('integrity="sha512-', html)
                self.assertIn('crossorigin="anonymous"', html)
                if bundle == "afat-datalist-js":
                    self.assertIn('type="module"', html)

    @override_settings(USE_SRI=False)
    def test_disabled_integrity_keeps_stylesheet(self):
        html = render_to_string("afat/bundles/afat-css.html")
        self.assertIn('rel="stylesheet"', html)
        self.assertNotIn("integrity=", html)
        self.assertNotIn("crossorigin=", html)


class TestAfatFilters(BaseTestCase):
    """
    Test template filters
    """

    def test_month_name_filter(self):
        """
        Test month_name

        :return:
        """

        context = Context(dict_={"month": 5})
        template_to_render = Template(
            template_string="{% load afat %} {{ month|month_name }}"
        )

        rendered_template = template_to_render.render(context=context)

        self.assertInHTML(needle="May", haystack=rendered_template)


class TestSumValuesFilter(BaseTestCase):
    """
    Test the sum_values filter
    """

    def test_sum_values(self):
        """
        Test sum_values

        :return:
        :rtype:
        """

        context = Context(dict_={"test_dict": {"a": 1, "b": 2, "c": 3}})
        template_to_render = Template(
            template_string="{% load afat %} {{ test_dict|sum_values }}"
        )

        rendered_template = template_to_render.render(context=context)

        self.assertInHTML(needle="6", haystack=rendered_template)
