"""
    Admin dashboard: histograms of farm characteristics (area, paid FTE, ...).

    Charts are computed server-side and rendered as inline SVG (no JS charting
    library needed). They are served at /admin/dashboard/<metric>/ behind
    admin.site.admin_view, so only staff users can access them.

    To add a histogram, add an entry to METRICS (the key is used in the URL).
"""
import math
from decimal import Decimal
from statistics import median, median_low

from django.contrib import admin
from django.db import models
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from .models import CENSUS_PERIMETER, Farm

# One entry per histogram. "widths" are the selectable bin widths, "maxes" the
# selectable caps.
#   kind "amount": bins start at 0, values >= cap fall in a final "≥ cap" bin.
#   kind "year":   bins run from the cap to the current year, earlier years fall
#                  in a first "< cap" bin.
METRICS = {
    "area": {
        "field": "area",
        "tab": "Surface",
        "kind": "amount",
        "unit": "ha",
        "width_label": "Largeur des classes (ha)",
        "cap_label": "Regrouper au-delà de (ha)",
        "title": "surfaces des fermes",
        "heading": "Distribution des surfaces maraîchères",
        "x_title": "Surface dédiée aux légumes (ha)",
        "count_label": "Fermes avec surface",
        "median_label": "Surface médiane",
        "mean_label": "Surface moyenne",
        "total_label": "Surface totale",
        "projected_label": "Surface totale projetée",
        "missing_label": "sans surface renseignée",
        "widths": ["0.1", "0.25", "0.5", "1"],
        "default_width": "0.5",
        "maxes": ["2", "5", "10", "20"],
        "default_max": "5",
    },
    "fte": {
        "field": "FTE",
        "tab": "ETP rémunérés",
        "kind": "amount",
        "unit": "ETP",
        "width_label": "Largeur des classes (ETP)",
        "cap_label": "Regrouper au-delà de (ETP)",
        "title": "ETP rémunérés",
        "heading": "Distribution du nombre d'équivalents temps plein rémunérés",
        "x_title": "Équivalents temps plein rémunérés dédiés aux légumes (ETP)",
        "count_label": "Fermes avec ETP renseignés",
        "median_label": "ETP médian",
        "mean_label": "ETP moyen",
        "total_label": "Total ETP",
        "projected_label": "Total ETP projeté",
        "missing_label": "sans ETP renseignés",
        "widths": ["0.5", "1", "2"],
        "default_width": "0.5",
        "maxes": ["5", "10", "20"],
        "default_max": "10",
    },
    "start_year": {
        "field": "start_year",
        "kind": "year",
        "tab": "Installations et cessations",
        "unit": "",
        "width_label": "Largeur des classes (années)",
        "cap_label": "Regrouper avant",
        "title": "installations et cessations",
        "heading": "Installations et cessations par année",
        "x_title": "Année",
        "bin_header": "Année",
        "count_label": "Fermes avec année d'installation",
        "missing_label": "sans année d'installation renseignée",
        "widths": ["1", "2", "5"],
        "default_width": "1",
        "maxes": ["1990", "2000", "2010"],
        "default_max": "2000",
        "series_label": "Installations",
        # Second series drawn below the zero line: farms that stopped, by end year.
        # The only place where the dashboard counts farms that are not active.
        "negative": {
            "field": "end_year",
            "label": "Cessations",
            "count_label": "Cessations renseignées",
        },
    },
}
DEFAULT_METRIC = "area"

# SVG geometry (viewBox units)
CHART_W, CHART_H = 720, 320
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 44, 12, 16, 48
BAR_GAP = 2
BAR_RADIUS = 4


def _fmt(value):
    """Format a Decimal without useless trailing zeros (0.50 -> 0,5)."""
    text = format(value.normalize(), "f")
    return text.replace(".", ",")


def _nice_step(max_count, target_ticks=5):
    """Integer tick step giving roughly target_ticks gridlines."""
    if max_count <= target_ticks:
        return 1
    raw = max_count / target_ticks
    magnitude = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 5, 10):
        if factor * magnitude >= raw:
            return int(factor * magnitude)
    return int(10 * magnitude)


def _bar_path(x, y, w, h, r=BAR_RADIUS):
    """Column with rounded top corners and a square base."""
    r = min(r, h, w / 2)
    return (f"M{x:.2f},{y + h:.2f} L{x:.2f},{y + r:.2f} Q{x:.2f},{y:.2f} {x + r:.2f},{y:.2f} "
            f"L{x + w - r:.2f},{y:.2f} Q{x + w:.2f},{y:.2f} {x + w:.2f},{y + r:.2f} "
            f"L{x + w:.2f},{y + h:.2f} Z")


def compute_bins(areas, bin_width, max_area):
    """
        Count areas into equal-width bins [k*w, (k+1)*w) up to max_area,
        plus a final overflow bin [max_area, +inf).
    """
    n_bins = int(max_area / bin_width)
    counts = [0] * (n_bins + 1)
    for area in areas:
        index = int(area // bin_width)
        counts[min(index, n_bins)] += 1

    bins = []
    for k, count in enumerate(counts):
        low = bin_width * k
        if k < n_bins:
            label = f"{_fmt(low)}–{_fmt(low + bin_width)}"
        else:
            label = f"≥ {_fmt(max_area)}"
        bins.append({"label": label, "count": count})
    return bins


def compute_year_bins(years, width, start, end):
    """
        Count years into a first "< start" bin, then bins of `width` years from
        start up to end (included), e.g. "2015" or "2015–2019".
    """
    bins = [{"label": f"< {start}", "count": sum(1 for y in years if y < start)}]
    for low in range(start, end + 1, width):
        high = min(low + width - 1, end)
        bins.append({
            "label": str(low) if low == high else f"{low}–{high}",
            "count": sum(1 for y in years if low <= y <= high),
        })
    return bins


def _coverage(n_filled, n_total):
    """e.g. "227/383 (59 %)": farms with a value / farms counted (percentage)."""
    percent = round(100 * n_filled / n_total) if n_total else 0
    return f"{n_filled}/{n_total} ({percent} %)"


def _stats(config, values, n_total):
    """Headline figures as (label, value, hint) triples; hint is an optional explanation."""
    if not values:
        return None
    coverage = _coverage(len(values), n_total)
    if config["kind"] == "year":
        return [
            (config["count_label"], coverage, None),
            ("Année médiane", median_low(values), None),
            ("Plus ancienne", values[0], None),
            ("Plus récente", values[-1], None),
        ]
    unit = f" {config['unit']}"
    mean = sum(values) / len(values)
    stats = [
        (config["count_label"], coverage, None),
        (config["median_label"], _fmt(Decimal(median(values)).quantize(Decimal("0.01"))) + unit, None),
        (config["mean_label"], _fmt(mean.quantize(Decimal("0.01"))) + unit, None),
        (config["total_label"], _fmt(sum(values)) + unit, None),
    ]
    n_missing = n_total - len(values)
    if n_missing:
        # Extrapolation: the farms without data are assumed to look like the others
        projected = (mean * n_total).quantize(Decimal("1"))
        stats.append((
            config["projected_label"],
            "≈ " + _fmt(projected) + unit,
            f"Moyenne × {n_total} fermes, en supposant que "
            + ("la ferme sans donnée ressemble" if n_missing == 1
               else f"les {n_missing} fermes sans donnée ressemblent")
            + " aux autres.",
        ))
    return stats


def bin_filters(config, bin_width, max_value, end=None):
    """
        Admin changelist lookups selecting the farms of each bin, in the same
        order as compute_bins / compute_year_bins.
    """
    field = config["field"]
    if config["kind"] == "year":
        start, width = int(max_value), int(bin_width)
        filters = [{f"{field}__lt": start}]
        for low in range(start, end + 1, width):
            filters.append({f"{field}__gte": low, f"{field}__lte": min(low + width - 1, end)})
        return filters

    width, cap = Decimal(bin_width), Decimal(max_value)
    n_bins = int(cap / width)
    filters = [{f"{field}__gte": width * k, f"{field}__lt": width * (k + 1)} for k in range(n_bins)]
    filters.append({f"{field}__gte": cap})
    return filters


def farm_list_url(lookups, active=True):
    """Admin farm list filtered like the dashboard: census perimeter, active farms unless active=False."""
    params = {"perimetre": "in", **lookups}
    if active:
        params["end_year__isnull"] = "True"
    return reverse("admin:census_farm_changelist") + "?" + urlencode(params)


def _bar_path_down(x, y, w, h, r=BAR_RADIUS):
    """Column hanging below the zero line: square at the top, rounded bottom corners."""
    r = min(r, h, w / 2)
    return (f"M{x:.2f},{y:.2f} L{x:.2f},{y + h - r:.2f} Q{x:.2f},{y + h:.2f} {x + r:.2f},{y + h:.2f} "
            f"L{x + w - r:.2f},{y + h:.2f} Q{x + w:.2f},{y + h:.2f} {x + w:.2f},{y + h - r:.2f} "
            f"L{x + w:.2f},{y:.2f} Z")


def build_chart(bins, urls=None, neg_bins=None, neg_urls=None):
    """
        SVG geometry of the histogram. With neg_bins (same bins as `bins`), a second
        series is drawn downwards from the zero line, on the same scale.
    """
    max_pos = max((b["count"] for b in bins), default=0)
    max_neg = max((b["count"] for b in neg_bins), default=0) if neg_bins else 0
    step = _nice_step(max(max_pos, max_neg))
    up = max(step, math.ceil(max_pos / step) * step)
    down = math.ceil(max_neg / step) * step

    plot_w = CHART_W - MARGIN_L - MARGIN_R
    plot_h = CHART_H - MARGIN_T - MARGIN_B
    scale = plot_h / (up + down)
    slot = plot_w / len(bins)
    zero = MARGIN_T + up * scale
    bottom = MARGIN_T + plot_h

    # Only label every n-th bin on the x axis if they would collide. The last bin
    # is always labelled; the regular label just before it is dropped if too close.
    label_every = max(1, math.ceil(len(bins) * 56 / plot_w))
    last = len(bins) - 1
    labelled = {i for i in range(0, last + 1, label_every) if last - i >= label_every or i == last} | {last}

    bars = []
    for i, b in enumerate(bins):
        x = MARGIN_L + i * slot + BAR_GAP / 2
        w = slot - BAR_GAP
        h = scale * b["count"]
        bar = {
            **b,
            "path": _bar_path(x, zero - h, w, h) if b["count"] else "",
            # Hit targets cover the whole slot height, bigger than the mark.
            "hit_x": f"{MARGIN_L + i * slot:.2f}",
            "hit_w": f"{slot:.2f}",
            "label_x": f"{x + w / 2:.2f}",
            "show_label": i in labelled,
            # Link to the matching farms in the admin (empty bars have nothing to show)
            "url": urls[i] if urls and b["count"] else None,
            "neg": None,
        }
        if neg_bins:
            n = neg_bins[i]["count"]
            bar["neg"] = {
                "count": n,
                "path": _bar_path_down(x, zero, w, scale * n) if n else "",
                "url": neg_urls[i] if neg_urls and n else None,
            }
        bars.append(bar)

    ticks = [{"value": v, "y": f"{zero - scale * v:.2f}"} for v in range(0, up + 1, step)]
    # Below the zero line, ticks show counts (positive numbers) of the second series
    ticks += [{"value": v, "y": f"{zero + scale * v:.2f}"} for v in range(step, down + 1, step)]

    return {
        "width": CHART_W,
        "height": CHART_H,
        "bars": bars,
        "ticks": ticks,
        "has_neg": bool(neg_bins),
        "plot_top": MARGIN_T,
        "pos_h": f"{zero - MARGIN_T:.2f}",
        "neg_h": f"{bottom - zero:.2f}",
        "plot_h": plot_h,
        "baseline": f"{zero:.2f}",
        "x_left": MARGIN_L,
        "x_right": CHART_W - MARGIN_R,
        "x_label_y": bottom + 18,
        "x_title_x": MARGIN_L + plot_w / 2,
        "x_title_y": CHART_H - 6,
        "y_title_x": 12,
        "y_title_y": MARGIN_T + plot_h / 2,
    }


def dashboard_farms():
    """
        Farms described by the dashboard: the active farms of the census, i.e. public
        farms without an end year (hidden active farms are test farms or outside the
        census). Only the cessations use stopped_farms() instead.
    """
    return Farm.objects.filter(CENSUS_PERIMETER, end_year__isnull=True)


def stopped_farms():
    """Farms of the census that stopped (even if hidden since)."""
    return Farm.objects.filter(CENSUS_PERIMETER, end_year__isnull=False)


def _choice(request, name, allowed, default):
    value = request.GET.get(name, default)
    return value if value in allowed else default


def dashboard_index(request):
    return redirect("admin-dashboard-histogram", metric=DEFAULT_METRIC)


def histogram_dashboard(request, metric):
    if metric not in METRICS:
        raise Http404("Unknown histogram")
    config = METRICS[metric]
    field = config["field"]

    bin_width = _choice(request, "width", config["widths"], config["default_width"])
    max_value = _choice(request, "max", config["maxes"], config["default_max"])
    farms = dashboard_farms()

    values = sorted(v for v in farms.values_list(field, flat=True) if v is not None)
    n_missing = farms.filter(**{f"{field}__isnull": True}).count()

    negative = config.get("negative")
    neg_values = []
    if negative:
        neg_values = sorted(stopped_farms().filter(**{f"{negative['field']}__isnull": False})
                            .values_list(negative["field"], flat=True))

    neg_bins = neg_urls = None
    if config["kind"] == "year":
        end = max([timezone.now().year] + values[-1:] + neg_values[-1:])
        bins = compute_year_bins(values, int(bin_width), int(max_value), end)
        if negative:
            neg_bins = compute_year_bins(neg_values, int(bin_width), int(max_value), end)
            neg_urls = [farm_list_url(lookups, active=False) for lookups in
                        bin_filters({**config, "field": negative["field"]}, bin_width, max_value, end)]
    else:
        end = None
        bins = compute_bins(values, Decimal(bin_width), Decimal(max_value))
    urls = [farm_list_url(lookups) for lookups in bin_filters(config, bin_width, max_value, end)]

    stats = _stats(config, values, len(values) + n_missing)
    if stats is not None and negative:
        stats.append((negative["count_label"], len(neg_values), None))

    context = {
        **admin.site.each_context(request),
        "title": f"Tableau de bord — {config['title']}",
        "metric": metric,
        "config": config,
        "tabs": _tabs(),
        "chart": build_chart(bins, urls, neg_bins, neg_urls),
        "negative": negative,
        "bins": bins,
        "stats": stats,
        "unit_suffix": f" {config['unit']}" if config["unit"] else "",
        "unit_paren": f" ({config['unit']})" if config["unit"] else "",
        "n_missing": n_missing,
        "bin_widths": [(w, _fmt(Decimal(w))) for w in config["widths"]],
        "max_values": [(m, _fmt(Decimal(m))) for m in config["maxes"]],
        "bin_width": bin_width,
        "max_value": max_value,
    }
    return TemplateResponse(request, "admin/census/dashboard.html", context)


def _parse_gps(text):
    """'lat, lon' -> (lat, lon) floats, or None if missing/invalid."""
    try:
        lat, lon = (float(part) for part in (text or "").split(","))
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _tabs():
    """(key, label, url) of every dashboard page, shown as tabs."""
    return ([(key, m["tab"], reverse("admin-dashboard-histogram", args=(key,))) for key, m in METRICS.items()]
            + [(key, m["tab"], reverse("admin-dashboard-categories", args=(key,))) for key, m in CATEGORY_METRICS.items()]
            + [("map", "Carte", reverse("admin-dashboard-map")),
               ("coverage", "Complétude", reverse("admin-dashboard-coverage"))])


def farm_map_dashboard(request):
    farms = dashboard_farms().select_related("municipality").order_by("name")

    points, n_unlocated = [], 0
    for farm in farms:
        coords, approximate = _parse_gps(farm.GPS_coordinates), False
        if coords is None:
            coords, approximate = _parse_gps(farm.municipality.GPS_coordinates), True
        if coords is None:
            n_unlocated += 1
            continue
        points.append({
            "lat": coords[0],
            "lon": coords[1],
            "approximate": approximate,
            "name": farm.name,
            "municipality": farm.municipality.name,
            "area": _fmt(farm.area) if farm.area is not None else None,
            "fte": _fmt(farm.FTE) if farm.FTE is not None else None,
            "production": farm.production,
            "validated": farm.edited_by_user,
            "admin_url": reverse("admin:census_farm_change", args=(farm.pk,)),
        })

    n_validated = sum(p["validated"] for p in points)
    context = {
        **admin.site.each_context(request),
        "title": "Tableau de bord — carte des fermes",
        "metric": "map",
        "tabs": _tabs(),
        "points": points,
        "n_points": len(points),
        "n_validated": n_validated,
        "n_not_validated": len(points) - n_validated,
        "n_approximate": sum(p["approximate"] for p in points),
        "n_unlocated": n_unlocated,
    }
    return TemplateResponse(request, "admin/census/dashboard_map.html", context)


# Groups of the coverage tab, in display order.
COVERAGE_GROUPS = {
    "contact": "Identification et contact",
    "characteristics": "Caractéristiques de la ferme",
    "campaign_2026": "Campagne 2026",
}

# Fields of the public form shown on the coverage tab, with a short label, in
# display order within their group.
# Left out: name, municipality and cgu_consent (required), consent (a checkbox,
# always True/False) and end_year (empty on purpose for active farms).
# "only_if" restricts the denominator to farms for which the question applies.
COVERAGE_FIELDS = [
    {"group": "contact", "field": "email", "label": "Adresse e-mail"},
    {"group": "contact", "field": "phone", "label": "Téléphone"},
    {"group": "contact", "field": "address", "label": "Adresse"},
    {"group": "contact", "field": "website", "label": "Site web"},
    {"group": "contact", "field": "fb_page", "label": "Page Facebook"},
    {"group": "characteristics", "field": "area", "label": "Surface"},
    {"group": "characteristics", "field": "FTE", "label": "ETP rémunérés"},
    {"group": "characteristics", "field": "FTEv", "label": "ETP non rémunérés"},
    {"group": "characteristics", "field": "production", "label": "Mode de production"},
    {"group": "characteristics", "field": "start_year", "label": "Année d'installation"},
    {"group": "campaign_2026", "field": "cover_crop", "label": "Couverts végétaux (oui/non)"},
    {"group": "campaign_2026", "field": "why_no_cover_crop", "label": "Raisons sans couverts végétaux",
     "only_if": {"cover_crop": False}, "note": "parmi les fermes ayant répondu « Non » aux couverts végétaux"},
    {"group": "campaign_2026", "field": "research_priorities", "label": "Priorités de recherche"},
]
COVERAGE_SPECS = {spec["field"]: spec for spec in COVERAGE_FIELDS}

VALIDATION_FILTERS = {
    "any": "Validées ou non",
    "validated": "Validées par le/la maraîcher·ère",
    "not_validated": "Non validées",
}
DEFAULT_VALIDATION = "any"


def _filled(field):
    """Q object: the field holds an answer (not NULL, not an empty string)."""
    q = Q(**{f"{field}__isnull": False})
    if isinstance(Farm._meta.get_field(field), (models.CharField, models.TextField)):
        q &= ~Q(**{field: ""})
    return q


def missing_q(spec):
    """
        Q object: farms for which the question of a COVERAGE_FIELDS entry applies but
        has no answer. Used by the coverage tab and the admin "champ non renseigné" filter.
    """
    return Q(**spec.get("only_if", {})) & ~_filled(spec["field"])


def compute_coverage(farms):
    """One row per COVERAGE_FIELDS entry, in COVERAGE_FIELDS order."""
    aggregates = {}
    for i, spec in enumerate(COVERAGE_FIELDS):
        scope = Q(**spec.get("only_if", {}))
        aggregates[f"filled_{i}"] = Count("pk", filter=scope & _filled(spec["field"]))
        aggregates[f"total_{i}"] = Count("pk", filter=scope)
    counts = farms.aggregate(**aggregates)

    rows = []
    for i, spec in enumerate(COVERAGE_FIELDS):
        filled, total = counts[f"filled_{i}"], counts[f"total_{i}"]
        percent = 100 * filled / total if total else 0
        rows.append({
            "field": spec["field"],
            "label": spec["label"],
            "note": spec.get("note"),
            "group": spec["group"],
            "filled": filled,
            "missing": total - filled,
            "total": total,
            "percent": percent,
            "bar_width": f"{percent:.1f}",
            "text": _coverage(filled, total),
        })
    return rows


def coverage_dashboard(request):
    validation = _choice(request, "validation", VALIDATION_FILTERS, DEFAULT_VALIDATION)

    farms = dashboard_farms()
    extra_lookups = {}
    if validation != "any":
        farms = farms.filter(edited_by_user=(validation == "validated"))
        extra_lookups["edited_by_user__exact"] = 1 if validation == "validated" else 0

    rows = compute_coverage(farms)
    for row in rows:
        # The gray part of the bar links to the farms missing this information
        row["missing_url"] = (farm_list_url({"manquant": row["field"], **extra_lookups})
                              if row["missing"] else None)
    groups = [{"label": label, "rows": [r for r in rows if r["group"] == key]}
              for key, label in COVERAGE_GROUPS.items()]

    context = {
        **admin.site.each_context(request),
        "title": "Tableau de bord — complétude des données",
        "metric": "coverage",
        "tabs": _tabs(),
        "rows": rows,
        "groups": groups,
        "n_farms": farms.count(),
        "validation_filters": VALIDATION_FILTERS.items(),
        "validation": validation,
    }
    return TemplateResponse(request, "admin/census/dashboard_coverage.html", context)


# Bar charts of a field with a fixed list of choices (one bar per choice, in the
# order of the model's choices). The key is used in the URL.
CATEGORY_METRICS = {
    "production": {
        "field": "production",
        "tab": "Mode de production",
        "title": "modes de production",
        "heading": "Répartition des fermes par mode de production",
        "count_label": "Fermes avec mode de production",
        "missing_label": "sans mode de production renseigné",
    },
}


def compute_categories(values, choices):
    """
        One row per choice: count and share among the farms that answered
        (percentages add up to 100 %).
    """
    n_answered = len(values)
    rows = []
    for value, label in choices:
        count = sum(1 for v in values if v == value)
        percent = 100 * count / n_answered if n_answered else 0
        rows.append({
            "value": value,
            "label": label,
            "count": count,
            "percent": percent,
            "bar_width": f"{percent:.1f}",
            "text": f"{count} ferme{'s' if count > 1 else ''} ({round(percent)} %)",
        })
    return rows


def category_dashboard(request, metric):
    if metric not in CATEGORY_METRICS:
        raise Http404("Unknown bar chart")
    config = CATEGORY_METRICS[metric]
    field = config["field"]
    farms = dashboard_farms()
    choices = [(k, v) for k, v in Farm._meta.get_field(field).choices if k not in (None, "")]
    values = [v for v in farms.values_list(field, flat=True) if v not in (None, "")]
    n_total = farms.count()

    rows = compute_categories(values, choices)
    for row in rows:
        row["url"] = farm_list_url({f"{field}__exact": row["value"]}) if row["count"] else None

    context = {
        **admin.site.each_context(request),
        "title": f"Tableau de bord — {config['title']}",
        "metric": metric,
        "config": config,
        "tabs": _tabs(),
        "rows": rows,
        "stats": [(config["count_label"], _coverage(len(values), n_total), None)],
        "n_answered": len(values),
        "n_missing": n_total - len(values),
    }
    return TemplateResponse(request, "admin/census/dashboard_categories.html", context)
