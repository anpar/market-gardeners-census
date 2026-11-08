from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .dashboard import compute_bins
from .models import Farm, Municipality


class ComputeBinsTestCase(TestCase):
    def test_bins_and_overflow(self):
        areas = [Decimal(a) for a in ["0", "0.49", "0.5", "1.2", "4.99", "5", "12"]]
        bins = compute_bins(areas, Decimal("0.5"), Decimal("5"))

        self.assertEqual(len(bins), 11)
        self.assertEqual(bins[0], {"label": "0–0,5", "count": 2})
        self.assertEqual(bins[1]["count"], 1)
        self.assertEqual(bins[2]["count"], 1)
        self.assertEqual(bins[9]["count"], 1)
        self.assertEqual(bins[10], {"label": "≥ 5", "count": 2})
        self.assertEqual(sum(b["count"] for b in bins), len(areas))


class DashboardViewTestCase(TestCase):
    def setUp(self):
        genappe = Municipality.objects.create(name="Genappe", province="Brabant wallon",
                                              area=90.35, population=16165)
        Farm.objects.create(name="A", municipality=genappe, area=Decimal("0.8"))
        Farm.objects.create(name="B", municipality=genappe, area=Decimal("2.5"))
        Farm.objects.create(name="C", municipality=genappe, area=Decimal("1.0"), end_year=2020)
        Farm.objects.create(name="D", municipality=genappe)
        self.url = reverse("admin-dashboard")

    def test_requires_staff(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)

    def test_renders_for_staff(self):
        self.client.force_login(User.objects.create_superuser("admin", "a@b.c", "pw"))

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stats"]["count"], 2)  # active farms only
        self.assertEqual(response.context["n_missing"], 1)
        self.assertContains(response, "<svg")

        response = self.client.get(self.url, {"scope": "all", "width": "1", "max": "bogus"})
        self.assertEqual(response.context["stats"]["count"], 3)
        self.assertEqual(response.context["max_area"], "5")

    def test_admin_index_links_to_dashboard(self):
        self.client.force_login(User.objects.create_superuser("admin", "a@b.c", "pw"))
        self.assertContains(self.client.get(reverse("admin:index")), self.url)
