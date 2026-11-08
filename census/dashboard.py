"""
    Admin dashboard: histogram of farm areas.

    The chart is computed server-side and rendered as inline SVG (no JS charting
    library needed). It is served at /admin/dashboard/ behind admin.site.admin_view,
    so only staff users can access it.
"""
import math
from decimal import Decimal
from statistics import median

from django.contrib import admin
from django.template.response import TemplateResponse

from .models import Farm

BIN_WIDTHS = ["0.1", "0.25", "0.5", "1"]  # ha
DEFAULT_BIN_WIDTH = "0.5"
MAX_AREAS = ["2", "5", "10", "20"]  # ha, larger areas fall in a final "≥ max" bin
DEFAULT_MAX_AREA = "5"

SCOPES = {
    "active": "Fermes actives",
    "all": "Toutes les fermes",
}
DEFAULT_SCOPE = "active"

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


def build_chart(bins):
    max_count = max((b["count"] for b in bins), default=0)
    step = _nice_step(max_count)
    y_max = max(step, math.ceil(max_count / step) * step)

    plot_w = CHART_W - MARGIN_L - MARGIN_R
    plot_h = CHART_H - MARGIN_T - MARGIN_B
    slot = plot_w / len(bins)
    baseline = MARGIN_T + plot_h

    # Only label every n-th bin on the x axis if they would collide.
    label_every = max(1, math.ceil(len(bins) * 56 / plot_w))

    bars = []
    for i, b in enumerate(bins):
        x = MARGIN_L + i * slot + BAR_GAP / 2
        w = slot - BAR_GAP
        h = plot_h * b["count"] / y_max
        bars.append({
            **b,
            "path": _bar_path(x, baseline - h, w, h) if b["count"] else "",
            # Hit target covers the whole slot height, bigger than the mark.
            "hit_x": f"{MARGIN_L + i * slot:.2f}",
            "hit_w": f"{slot:.2f}",
            "label_x": f"{x + w / 2:.2f}",
            "show_label": i % label_every == 0 or i == len(bins) - 1,
        })

    ticks = [{"value": v, "y": f"{baseline - plot_h * v / y_max:.2f}"}
             for v in range(0, y_max + 1, step)]

    return {
        "width": CHART_W,
        "height": CHART_H,
        "bars": bars,
        "ticks": ticks,
        "plot_top": MARGIN_T,
        "plot_h": plot_h,
        "baseline": f"{baseline:.2f}",
        "x_left": MARGIN_L,
        "x_right": CHART_W - MARGIN_R,
        "x_label_y": baseline + 18,
        "x_title_x": MARGIN_L + plot_w / 2,
        "x_title_y": CHART_H - 6,
        "y_title_x": 12,
        "y_title_y": MARGIN_T + plot_h / 2,
    }


def _choice(request, name, allowed, default):
    value = request.GET.get(name, default)
    return value if value in allowed else default


def farm_area_dashboard(request):
    bin_width = _choice(request, "width", BIN_WIDTHS, DEFAULT_BIN_WIDTH)
    max_area = _choice(request, "max", MAX_AREAS, DEFAULT_MAX_AREA)
    scope = _choice(request, "scope", SCOPES, DEFAULT_SCOPE)

    farms = Farm.objects.all()
    if scope == "active":
        farms = farms.filter(end_year__isnull=True)

    areas = sorted(a for a in farms.values_list("area", flat=True) if a is not None)
    n_missing = farms.filter(area__isnull=True).count()

    bins = compute_bins(areas, Decimal(bin_width), Decimal(max_area))

    stats = None
    if areas:
        stats = {
            "count": len(areas),
            "median": _fmt(Decimal(median(areas)).quantize(Decimal("0.01"))),
            "mean": _fmt((sum(areas) / len(areas)).quantize(Decimal("0.01"))),
            "total": _fmt(sum(areas)),
        }

    context = {
        **admin.site.each_context(request),
        "title": "Tableau de bord — surfaces des fermes",
        "chart": build_chart(bins),
        "bins": bins,
        "stats": stats,
        "n_missing": n_missing,
        "bin_widths": [(w, _fmt(Decimal(w))) for w in BIN_WIDTHS],
        "max_areas": [(m, _fmt(Decimal(m))) for m in MAX_AREAS],
        "scopes": SCOPES.items(),
        "bin_width": bin_width,
        "max_area": max_area,
        "scope": scope,
    }
    return TemplateResponse(request, "admin/census/dashboard.html", context)
