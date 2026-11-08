from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .dashboard import compute_bins, compute_year_bins
from .factories import make_farm, make_municipality, make_superuser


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
        genappe = make_municipality()
        make_farm(genappe, area=Decimal("0.8"), FTE=Decimal("1.0"))
        make_farm(genappe, area=Decimal("2.5"), FTE=Decimal("12.5"))
        make_farm(genappe, area=Decimal("1.0"), FTE=Decimal("3.0"), end_year=2020)
        make_farm(genappe)
        self.area_url = reverse("admin-dashboard-histogram", args=("area",))
        self.fte_url = reverse("admin-dashboard-histogram", args=("fte",))

    def login(self):
        self.client.force_login(make_superuser())

    def test_requires_staff(self):
        for url in [reverse("admin-dashboard"), self.area_url, self.fte_url]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("admin:login"), response["Location"])

    def test_index_redirects_to_area(self):
        self.login()
        self.assertRedirects(self.client.get(reverse("admin-dashboard")), self.area_url)

    def test_unknown_metric_404(self):
        self.login()
        self.assertEqual(self.client.get(reverse("admin-dashboard-histogram", args=("nope",))).status_code, 404)

    def test_area(self):
        self.login()

        response = self.client.get(self.area_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stats"][0][:2], ("Fermes avec surface", "2/3 (67 %)"))  # active only
        # (0.8 + 2.5) / 2 = 1.65 ha on average, x 3 active farms = 4.95 -> about 5 ha
        self.assertEqual(response.context["stats"][4][:2], ("Surface totale projetée", "≈ 5 ha"))
        self.assertIn("que la ferme sans donnée ressemble aux autres", response.context["stats"][4][2])
        self.assertContains(response, "Surface totale projetée")
        self.assertEqual(response.context["n_missing"], 1)
        self.assertContains(response, "<svg")
        self.assertContains(response, "Surface dédiée aux légumes (ha)")

        response = self.client.get(self.area_url, {"scope": "all", "width": "1", "max": "bogus"})
        self.assertEqual(response.context["stats"][0][1], "2/3 (67 %)")  # "scope" is ignored: active farms only
        self.assertEqual(response.context["bin_width"], "1")
        self.assertEqual(response.context["max_value"], "5")  # invalid -> default

    def test_fte(self):
        self.login()

        response = self.client.get(self.fte_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stats"][0][1], "2/3 (67 %)")
        self.assertEqual(response.context["stats"][1][:2], ("ETP médian", "6,75 ETP"))
        # (1 + 12.5) / 2 = 6.75 x 3 = 20.25 -> about 20
        self.assertEqual(response.context["stats"][4][:2], ("Total ETP projeté", "≈ 20 ETP"))
        self.assertEqual(response.context["n_missing"], 1)
        self.assertContains(response, "Équivalents temps plein rémunérés")
        self.assertContains(response, "ETP médian")

        bins = response.context["bins"]
        self.assertEqual(len(bins), 21)  # 0.5-wide bins up to 10, plus overflow
        self.assertEqual(bins[2], {"label": "1–1,5", "count": 1})
        self.assertEqual(bins[-1], {"label": "≥ 10", "count": 1})

        # Area-only option ignored on the FTE chart
        response = self.client.get(self.fte_url, {"width": "0.1"})
        self.assertEqual(response.context["bin_width"], "0.5")

    def test_tabs_link_between_histograms(self):
        self.login()
        response = self.client.get(self.area_url)
        self.assertContains(response, f'href="{self.fte_url}"')
        self.assertContains(response, '<span aria-current="page">Surface</span>', html=True)

    def test_admin_index_links_to_dashboards(self):
        self.login()
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, self.area_url)
        self.assertContains(response, self.fte_url)
        self.assertContains(response, reverse("admin-dashboard-map"))


class StartYearHistogramTestCase(TestCase):
    def setUp(self):
        m = make_municipality()
        for year in [1985, 1999, 2000, 2015, 2015, 2017, None]:
            make_farm(m, start_year=year)
        make_farm(m, start_year=2010, end_year=2020)
        self.url = reverse("admin-dashboard-histogram", args=("start_year",))
        self.client.force_login(make_superuser())

    def test_default(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        bins = response.context["bins"]
        self.assertEqual(bins[0], {"label": "< 2000", "count": 2})
        self.assertEqual(bins[1], {"label": "2000", "count": 1})
        self.assertEqual(bins[11], {"label": "2010", "count": 0})  # stopped farm: not an active installation
        self.assertEqual(bins[16], {"label": "2015", "count": 2})
        self.assertEqual(bins[-1]["label"], str(timezone.now().year))
        self.assertEqual(sum(b["count"] for b in bins), 6)

        self.assertEqual([stat[:2] for stat in response.context["stats"]], [
            ("Fermes avec année d'installation", "6/7 (86 %)"),
            ("Année médiane", 2000),
            ("Plus ancienne", 1985),
            ("Plus récente", 2017),
            ("Cessations renseignées", 1),
        ])  # no projected total for years
        self.assertEqual(response.context["n_missing"], 1)
        self.assertContains(response, "Regrouper avant")
        self.assertContains(response, "Année médiane")
        self.assertNotContains(response, "ETP médian")

    def test_tab(self):
        response = self.client.get(self.url)
        self.assertContains(response, '<span aria-current="page">Installations et cessations</span>', html=True)
        self.assertContains(response, "Installations et cessations par année")
        self.assertNotContains(response, "Année d'installation</span>")
        # Installation links are restricted to active farms, cessation links are not
        bars = response.context["chart"]["bars"]
        self.assertTrue(all("end_year__isnull=True" in b["url"] for b in bars if b["url"]))
        self.assertTrue(all("end_year__isnull" not in b["neg"]["url"] for b in bars if b["neg"]["url"]))

    def test_options(self):
        response = self.client.get(self.url, {"width": "5", "max": "1990"})
        bins = response.context["bins"]
        self.assertEqual(bins[0], {"label": "< 1990", "count": 1})
        self.assertEqual(bins[2], {"label": "1995–1999", "count": 1})
        self.assertEqual(bins[5], {"label": "2010–2014", "count": 0})  # stopped farm not counted
        bar_2020 = response.context["chart"]["bars"][7]
        self.assertEqual((bar_2020["label"], bar_2020["neg"]["count"]), ("2020–2024", 1))  # ... but its cessation counts


class BarLinksTestCase(TestCase):
    """Each non-empty bar links to the admin farm list, filtered to exactly the farms of that bar."""

    def setUp(self):
        m = make_municipality()
        make_farm(m, area=Decimal("0.4"), FTE=Decimal("12"), start_year=1995)
        make_farm(m, area=Decimal("0.5"), FTE=Decimal("1"), start_year=2015)
        make_farm(m, area=Decimal("0.99"), FTE=Decimal("1.5"), start_year=2019)
        make_farm(m, area=Decimal("7"), start_year=2016, end_year=2020)   # inactive
        make_farm(m, area=Decimal("0.7"), start_year=2015, public=False)  # hidden
        self.client.force_login(make_superuser())

    def assert_links_match_counts(self, metric, **params):
        response = self.client.get(reverse("admin-dashboard-histogram", args=(metric,)), params)
        bars = response.context["chart"]["bars"]
        for bar in bars:
            with self.subTest(metric=metric, params=params, bar=bar["label"]):
                if bar["count"] == 0:
                    self.assertIsNone(bar["url"])
                    continue
                listing = self.client.get(bar["url"])
                self.assertEqual(listing.status_code, 200)  # the admin accepts the filters
                self.assertEqual(listing.context["cl"].result_count, bar["count"])
                self.assertContains(response, f'href="{bar["url"].replace("&", "&amp;")}"', count=2)  # bar + table

    def test_area(self):
        self.assert_links_match_counts("area")
        self.assert_links_match_counts("area", width="0.25", max="2")

    def test_fte(self):
        self.assert_links_match_counts("fte")

    def test_start_year(self):
        self.assert_links_match_counts("start_year")
        self.assert_links_match_counts("start_year", width="5", max="2010")

    def test_url_content(self):
        from .dashboard import METRICS, bin_filters, farm_list_url
        filters = bin_filters(METRICS["area"], "0.5", "5")
        self.assertEqual(filters[1], {"area__gte": Decimal("0.5"), "area__lt": Decimal("1.0")})
        self.assertEqual(filters[-1], {"area__gte": Decimal("5")})
        url = farm_list_url(filters[1])
        self.assertTrue(url.startswith(reverse("admin:census_farm_changelist") + "?"))
        self.assertIn("perimetre=in", url)
        self.assertIn("end_year__isnull=True", url)
        self.assertNotIn("end_year", farm_list_url(filters[1], active=False))


class ProjectedTotalTestCase(TestCase):
    def test_no_projection_when_complete(self):
        from .dashboard import METRICS, _stats
        stats = _stats(METRICS["area"], [Decimal("1"), Decimal("2")], n_total=2)
        self.assertEqual(len(stats), 4)

    def test_projection(self):
        from .dashboard import METRICS, _stats
        stats = _stats(METRICS["area"], [Decimal("1.00"), Decimal("2.00")], n_total=10)
        self.assertEqual(stats[-1][:2], ("Surface totale projetée", "≈ 15 ha"))
        self.assertIn("les 8 fermes sans donnée", stats[-1][2])


class CoverageTestCase(TestCase):
    def test_format(self):
        from .dashboard import _coverage
        self.assertEqual(_coverage(227, 383), "227/383 (59 %)")
        self.assertEqual(_coverage(3, 3), "3/3 (100 %)")
        self.assertEqual(_coverage(0, 0), "0/0 (0 %)")


class CessationsTestCase(TestCase):
    """Start-year histogram: cessations (end_year) drawn below the zero line."""

    def setUp(self):
        m = make_municipality()
        make_farm(m, start_year=2015)
        make_farm(m, start_year=2010, end_year=2015)
        make_farm(m, start_year=2012, end_year=2015)
        make_farm(m, start_year=None, end_year=2019)
        make_farm(m, start_year=1990, end_year=1998)
        make_farm(m, start_year=2011, end_year=2016, public=False)  # hidden once stopped: counted
        make_farm(m, start_year=2011, public=False)                 # hidden and active: never counted
        self.url = reverse("admin-dashboard-histogram", args=("start_year",))
        self.client.force_login(make_superuser())

    def bars(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return response, {b["label"]: b for b in response.context["chart"]["bars"]}

    def test_counts(self):
        response, bars = self.bars()
        self.assertEqual(bars["< 2000"]["neg"]["count"], 1)
        self.assertEqual(bars["2015"]["neg"]["count"], 2)
        self.assertEqual(bars["2019"]["neg"]["count"], 1)
        self.assertEqual(bars["2016"]["neg"]["count"], 1)  # hidden since it stopped: still a cessation
        self.assertEqual(sum(b["neg"]["count"] for b in bars.values()), 5)
        self.assertEqual(response.context["stats"][-1][:2], ("Cessations renseignées", 5))
        self.assertContains(response, "Cessations")
        self.assertContains(response, 'class="bar neg"', count=4)

    def test_installations_active_only(self):
        # Only the active public farm counts as an installation; cessations count all stopped farms
        response, bars = self.bars()
        self.assertEqual(sum(b["count"] for b in bars.values()), 1)
        self.assertEqual(bars["2015"]["count"], 1)
        self.assertEqual(response.context["stats"][0][1], "1/1 (100 %)")

    def test_wider_bins(self):
        _, bars = self.bars(width="5")
        self.assertEqual(bars["2015–2019"]["neg"]["count"], 4)

    def test_links_match_counts(self):
        _, bars = self.bars()
        for bar in bars.values():
            with self.subTest(bar=bar["label"]):
                if not bar["neg"]["count"]:
                    self.assertIsNone(bar["neg"]["url"])
                    continue
                self.assertIn("end_year__", bar["neg"]["url"])
                listing = self.client.get(bar["neg"]["url"])
                self.assertEqual(listing.context["cl"].result_count, bar["neg"]["count"])

    def test_other_histograms_have_no_cessations(self):
        response = self.client.get(reverse("admin-dashboard-histogram", args=("area",)))
        self.assertFalse(response.context["chart"]["has_neg"])
        self.assertNotContains(response, "Cessations")


class AxisLabelsTestCase(TestCase):
    def test_last_label_never_collides(self):
        from .dashboard import build_chart
        for n in range(2, 60):
            with self.subTest(n=n):
                bars = build_chart([{"label": str(i), "count": 1} for i in range(n)])["bars"]
                shown = [i for i, b in enumerate(bars) if b["show_label"]]
                self.assertEqual(shown[0], 0)
                self.assertEqual(shown[-1], n - 1)
                # No two shown labels closer than the regular spacing (the first gap)
                gaps = [b - a for a, b in zip(shown, shown[1:])]
                self.assertTrue(all(g >= gaps[0] for g in gaps))


class ComputeYearBinsTestCase(TestCase):
    def test_bins(self):
        bins = compute_year_bins([1990, 2001, 2004, 2005, 2026], width=5, start=2000, end=2026)
        self.assertEqual([b["label"] for b in bins],
                         ["< 2000", "2000–2004", "2005–2009", "2010–2014", "2015–2019", "2020–2024", "2025–2026"])
        self.assertEqual([b["count"] for b in bins], [1, 2, 1, 0, 0, 0, 1])

    def test_yearly(self):
        bins = compute_year_bins([2024, 2024], width=1, start=2023, end=2025)
        self.assertEqual(bins, [{"label": "< 2023", "count": 0}, {"label": "2023", "count": 0},
                                {"label": "2024", "count": 2}, {"label": "2025", "count": 0}])


class DashboardMapTestCase(TestCase):
    def setUp(self):
        self.url = reverse("admin-dashboard-map")
        self.genappe = make_municipality(name="Genappe", GPS_coordinates="50.61, 4.45")
        self.nowhere = make_municipality(name="Nulle part", GPS_coordinates="")
        self.located = make_farm(self.genappe, name="Exacte", GPS_coordinates="50.6, 4.4", edited_by_user=True,
                                 area=Decimal("1.50"), FTE=Decimal("2.0"), production="Bio certifié")
        self.approx = make_farm(self.genappe, name="Approx", GPS_coordinates=None, edited_by_user=False)
        self.lost = make_farm(self.nowhere, name="Perdue", GPS_coordinates="n'importe quoi")
        self.inactive = make_farm(self.genappe, name="Arrêtée", GPS_coordinates="50.5, 4.3", end_year=2020)

    def get(self, **params):
        self.client.force_login(make_superuser())
        return self.client.get(self.url, params)

    def test_requires_staff(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)

    def test_points(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        points = {p["name"]: p for p in response.context["points"]}

        self.assertEqual(set(points), {"Exacte", "Approx"})  # active only, located only
        exact = points["Exacte"]
        self.assertEqual((exact["lat"], exact["lon"]), (50.6, 4.4))
        self.assertFalse(exact["approximate"])
        self.assertTrue(exact["validated"])
        self.assertEqual(exact["municipality"], "Genappe")
        self.assertEqual(exact["area"], "1,5")
        self.assertEqual(exact["fte"], "2")
        self.assertEqual(exact["production"], "Bio certifié")
        self.assertEqual(exact["admin_url"], reverse("admin:census_farm_change", args=(self.located.pk,)))

        approx = points["Approx"]
        self.assertEqual((approx["lat"], approx["lon"]), (50.61, 4.45))  # municipality fallback
        self.assertTrue(approx["approximate"])
        self.assertFalse(approx["validated"])
        self.assertIsNone(approx["area"])

        self.assertEqual(response.context["n_validated"], 1)
        self.assertEqual(response.context["n_not_validated"], 1)
        self.assertEqual(response.context["n_approximate"], 1)
        self.assertEqual(response.context["n_unlocated"], 1)

    def test_scope_parameter_ignored(self):
        names = {p["name"] for p in self.get(scope="all").context["points"]}
        self.assertEqual(names, {"Exacte", "Approx"})  # stopped farm never shown

    def test_farm_names_are_escaped(self):
        make_farm(self.genappe, name="</script><script>alert(1)</script>", GPS_coordinates="50.1, 4.1")
        response = self.get()
        self.assertNotContains(response, "</script><script>alert(1)")

    def test_tabs(self):
        response = self.get()
        self.assertContains(response, '<span aria-current="page">Carte</span>', html=True)
        self.assertContains(response, f'href="{reverse("admin-dashboard-histogram", args=("area",))}"')


class CoverageDashboardTestCase(TestCase):
    def setUp(self):
        m = make_municipality()
        make_farm(m, edited_by_user=True, area=Decimal("1.5"), address="Rue 1", phone="+3210123456",
                  cover_crop=False, why_no_cover_crop="Pas le temps", FTEv=Decimal("0"))
        make_farm(m, edited_by_user=True, address="", website=None, cover_crop=False, why_no_cover_crop="")
        make_farm(m, edited_by_user=False, cover_crop=True, email=None)
        make_farm(m, edited_by_user=False, area=Decimal("3"), end_year=2020)  # inactive
        self.url = reverse("admin-dashboard-coverage")
        self.client.force_login(make_superuser())

    def rows(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return {r["field"]: r for r in response.context["rows"]}

    def test_requires_staff(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_coverage(self):
        rows = self.rows()
        self.assertEqual((rows["area"]["filled"], rows["area"]["total"]), (1, 3))
        self.assertEqual(rows["area"]["text"], "1/3 (33 %)")
        self.assertEqual(rows["address"]["filled"], 1)        # empty string doesn't count
        self.assertEqual(rows["email"]["filled"], 2)
        self.assertEqual(rows["phone"]["filled"], 1)
        self.assertEqual(rows["FTEv"]["filled"], 1)           # 0 is an answer
        self.assertEqual(rows["cover_crop"]["filled"], 3)     # False is an answer
        # Only asked to farms that answered "Non" to cover crops
        self.assertEqual((rows["why_no_cover_crop"]["filled"], rows["why_no_cover_crop"]["total"]), (1, 2))

    def test_excluded_fields(self):
        rows = self.rows()
        for field in ["name", "municipality", "cgu_consent", "consent", "end_year"]:
            self.assertNotIn(field, rows)

    def test_groups(self):
        response = self.client.get(self.url)
        groups = [(g["label"], [r["field"] for r in g["rows"]]) for g in response.context["groups"]]
        self.assertEqual(groups, [
            ("Identification et contact", ["email", "phone", "address", "website", "fb_page"]),
            ("Caractéristiques de la ferme", ["area", "FTE", "FTEv", "production", "start_year"]),
            ("Campagne 2026", ["cover_crop", "why_no_cover_crop", "research_priorities"]),
        ])
        for label, _ in groups:
            self.assertContains(response, f'<th scope="colgroup" colspan="4">{label}</th>', html=True)
        self.assertContains(response, "Raisons sans couverts végétaux")
        self.assertContains(response, '<span aria-current="page">Complétude</span>', html=True)

    def test_filters(self):
        self.assertEqual(self.rows(scope="all")["area"]["total"], 3)  # "scope" ignored: active farms only
        self.assertEqual(self.rows(validation="validated")["area"]["total"], 2)
        rows = self.rows(validation="not_validated")
        self.assertEqual((rows["area"]["filled"], rows["area"]["total"]), (0, 1))
        self.assertEqual(self.rows(validation="bogus")["area"]["total"], 3)

    def test_missing_links_match_counts(self):
        for validation in ["any", "validated", "not_validated"]:
            response = self.client.get(self.url, {"validation": validation})
            for row in response.context["rows"]:
                with self.subTest(validation=validation, field=row["field"]):
                    self.assertEqual(row["missing"], row["total"] - row["filled"])
                    if not row["missing"]:
                        self.assertIsNone(row["missing_url"])
                        continue
                    self.assertIn(f"manquant={row['field']}", row["missing_url"])
                    listing = self.client.get(row["missing_url"])
                    self.assertEqual(listing.status_code, 200)
                    self.assertEqual(listing.context["cl"].result_count, row["missing"])
                    # gray part of the bar + "Manquant" column
                    self.assertContains(response, f'href="{row["missing_url"].replace("&", "&amp;")}"', count=2)

    def test_missing_filter_in_admin(self):
        listing = self.client.get(reverse("admin:census_farm_changelist"), {"manquant": "why_no_cover_crop"})
        names = {f.why_no_cover_crop for f in listing.context["cl"].queryset}
        self.assertEqual(listing.context["cl"].result_count, 1)  # answered "Non" with an empty reason
        self.assertEqual(names, {""})
        self.assertContains(self.client.get(reverse("admin:census_farm_changelist")), "champ non renseigné")

    def test_no_farms(self):
        from .models import Farm
        Farm.objects.all().delete()
        rows = self.rows()
        self.assertEqual(rows["area"]["text"], "0/0 (0 %)")

    def test_admin_index_link(self):
        self.assertContains(self.client.get(reverse("admin:index")), self.url)


class HiddenFarmsExcludedTestCase(TestCase):
    """Hidden active farms (test farms, farms outside the census) never appear on the dashboard."""

    def setUp(self):
        m = make_municipality(GPS_coordinates="50.6, 4.4")
        make_farm(m, name="Publique", area=Decimal("1"), FTE=Decimal("1"), start_year=2020, GPS_coordinates="50.6, 4.4")
        make_farm(m, name="Cachée", public=False, area=Decimal("9"), FTE=Decimal("9"), start_year=2001,
                  GPS_coordinates="50.5, 4.3")
        self.client.force_login(make_superuser())

    def test_histograms(self):
        for metric in ["area", "fte", "start_year"]:
            with self.subTest(metric=metric):
                response = self.client.get(reverse("admin-dashboard-histogram", args=(metric,)))
                self.assertEqual(response.context["stats"][0][1], "1/1 (100 %)")
                self.assertEqual(sum(b["count"] for b in response.context["bins"]), 1)

    def test_map(self):
        response = self.client.get(reverse("admin-dashboard-map"))
        self.assertEqual([p["name"] for p in response.context["points"]], ["Publique"])

    def test_coverage(self):
        response = self.client.get(reverse("admin-dashboard-coverage"))
        self.assertEqual(response.context["n_farms"], 1)


class ProductionDashboardTestCase(TestCase):
    def setUp(self):
        m = make_municipality()
        for mode in ["Bio certifié", "Bio certifié", "Bio certifié", "Bio non-certifié", None]:
            make_farm(m, production=mode)
        make_farm(m, production="Conventionnel", end_year=2020)               # stopped
        make_farm(m, production="Conventionnel", public=False)                # hidden active: excluded
        self.url = reverse("admin-dashboard-categories", args=("production",))
        self.client.force_login(make_superuser())

    def get(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return response, {r["value"]: r for r in response.context["rows"]}

    def test_requires_staff(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_unknown_metric_404(self):
        self.assertEqual(self.client.get(reverse("admin-dashboard-categories", args=("nope",))).status_code, 404)

    def test_active(self):
        response, rows = self.get()
        # Model order, all choices shown (even empty)
        self.assertEqual([r["value"] for r in response.context["rows"]],
                         ["Bio certifié", "Bio non-certifié", "Conventionnel"])
        self.assertEqual(rows["Bio certifié"]["text"], "3 fermes (75 %)")
        self.assertEqual(rows["Bio non-certifié"]["text"], "1 ferme (25 %)")
        self.assertEqual(rows["Conventionnel"]["text"], "0 ferme (0 %)")
        self.assertIsNone(rows["Conventionnel"]["url"])
        self.assertEqual(response.context["stats"][0][:2], ("Fermes avec mode de production", "4/5 (80 %)"))
        self.assertContains(response, "1 ferme sans mode de production renseigné")
        self.assertContains(response, '<span aria-current="page">Mode de production</span>', html=True)

    def test_stopped_farms_excluded(self):
        response, rows = self.get(scope="all")  # "scope" is ignored
        self.assertEqual(rows["Conventionnel"]["count"], 0)  # neither the stopped farm nor the hidden one
        self.assertEqual(response.context["stats"][0][1], "4/5 (80 %)")
        self.assertAlmostEqual(sum(r["percent"] for r in rows.values()), 100)

    def test_links_match_counts(self):
        _, rows = self.get()
        for row in rows.values():
            with self.subTest(value=row["value"]):
                if not row["count"]:
                    continue
                listing = self.client.get(row["url"])
                self.assertEqual(listing.context["cl"].result_count, row["count"])

    def test_no_answers(self):
        from .models import Farm
        Farm.objects.update(production=None)
        response, _ = self.get()
        self.assertContains(response, "Aucune ferme avec une valeur renseignée.")
        self.assertEqual(response.context["stats"][0][1], "0/5 (0 %)")

    def test_admin_index_link(self):
        self.assertContains(self.client.get(reverse("admin:index")), self.url)


class ActiveFarmsOnlyTestCase(TestCase):
    """The dashboard describes active farms only (except cessations) and offers no "active / all" choice."""

    def setUp(self):
        m = make_municipality(GPS_coordinates="50.6, 4.4")
        make_farm(m, name="Active", area=Decimal("1"), FTE=Decimal("1"), start_year=2015,
                  production="Bio certifié", GPS_coordinates="50.6, 4.4")
        make_farm(m, name="Arrêtée", area=Decimal("2"), FTE=Decimal("2"), start_year=2010, end_year=2020,
                  production="Conventionnel", GPS_coordinates="50.5, 4.3")
        self.client.force_login(make_superuser())

    def test_every_page(self):
        pages = [reverse("admin-dashboard-histogram", args=(m,)) for m in ["area", "fte", "start_year"]] + [
            reverse("admin-dashboard-categories", args=("production",)),
            reverse("admin-dashboard-map"), reverse("admin-dashboard-coverage")]
        for url in pages:
            with self.subTest(url=url):
                response = self.client.get(url, {"scope": "all"})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'id="id_scope"')
                self.assertNotContains(response, "Toutes les fermes")
                self.assertContains(response, "porte sur les <b>fermes actives</b>")
                self.assertNotContains(response, "?scope=")

        def first_stat(url):
            return self.client.get(url, {"scope": "all"}).context["stats"][0][1]

        for metric in ["area", "fte", "start_year"]:
            self.assertEqual(first_stat(reverse("admin-dashboard-histogram", args=(metric,))), "1/1 (100 %)")
        self.assertEqual(first_stat(reverse("admin-dashboard-categories", args=("production",))), "1/1 (100 %)")
        self.assertEqual(len(self.client.get(reverse("admin-dashboard-map")).context["points"]), 1)
        self.assertEqual(self.client.get(reverse("admin-dashboard-coverage")).context["n_farms"], 1)
        # ... but the stopped farm is still a cessation
        start_year = self.client.get(reverse("admin-dashboard-histogram", args=("start_year",)))
        self.assertEqual(start_year.context["stats"][-1][:2], ("Cessations renseignées", 1))


class ParseGpsTestCase(TestCase):
    def test_parse(self):
        from .dashboard import _parse_gps
        self.assertEqual(_parse_gps("50.4, 4.5"), (50.4, 4.5))
        self.assertEqual(_parse_gps(" 50.4 ,4.5 "), (50.4, 4.5))
        for bad in [None, "", "50.4", "a, b", "1, 2, 3", "95, 4"]:
            with self.subTest(bad=bad):
                self.assertIsNone(_parse_gps(bad))
