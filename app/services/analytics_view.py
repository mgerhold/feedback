"""Presentation helpers for the analytics pages: chart specifications and labels of snapshot content.

A chart specification is a plain dictionary that the page passes to
`static/js/analytics-charts.js` in a `data-chart` attribute. It holds only
texts that are already translated and formatted, so the script needs no
knowledge of languages or number formats.
"""

from collections.abc import Sequence
from typing import Final
from typing import Optional

from app.schemas.questionnaire import Option
from app.schemas.questionnaire import Scale
from app.services.analytics import MatrixItemMean
from app.services.analytics import OptionCount
from app.services.analytics import ScaleStats
from app.services.localization import format_number
from app.services.localization import format_percent
from app.services.localization import gettext as _

type ChartSpec = dict[str, object]

_PERCENT_DECIMALS: Final = 1
_MEAN_DECIMALS: Final = 2
_HORIZONTAL_FROM_OPTIONS: Final = 6


def percent_text(percentage: Optional[float]) -> str:
    """A percentage on the scale of 0 to 100 in the locale’s style, or a dash when it is undefined."""
    return "–" if percentage is None else format_percent(percentage / 100, _PERCENT_DECIMALS)


def mean_text(value: Optional[float]) -> str:
    """A mean or median with two decimals, or a dash when it is undefined."""
    return "–" if value is None else format_number(value, _MEAN_DECIMALS)


def option_label(options: Sequence[Option], option_id: str) -> str:
    """The label of an option or matrix item; an unknown id is shown as it is."""
    for option in options:
        if option.id == option_id:
            return option.label.text()
    return option_id


def scale_value_label(scale: Scale, value: int) -> str:
    """The label of a scale value (end point or intermediate), or an empty string."""
    if value == scale.min and scale.min_label is not None:
        return scale.min_label.text()
    if value == scale.max and scale.max_label is not None:
        return scale.max_label.text()
    for entry in scale.labels:
        if entry.value == value:
            return entry.label.text()
    return ""


def _count_detail(count: int, percentage: Optional[float]) -> str:
    return f"{format_number(count)} ({percent_text(percentage)})"


def scale_chart(stats: ScaleStats, title: str) -> ChartSpec:
    """Distribution over every value of a rating scale, with counts."""
    return {
        "title": title,
        "labels": [str(entry.value) for entry in stats.distribution],
        "values": [entry.count for entry in stats.distribution],
        "details": [_count_detail(entry.count, entry.percentage) for entry in stats.distribution],
        "highlight": None,
        "horizontal": False,
        "axisTitle": _("Answers"),
        "min": None,
        "max": None,
    }


def options_chart(
    options: Sequence[Option],
    distribution: Sequence[OptionCount],
    title: str,
    highlighted_id: Optional[str] = None,
) -> ChartSpec:
    """Counts per option in the order of the question; one option can be highlighted (the desired midpoint)."""
    highlight: Final = next((i for i, entry in enumerate(distribution) if entry.option_id == highlighted_id), None)
    return {
        "title": title,
        "labels": [option_label(options, entry.option_id) for entry in distribution],
        "values": [entry.count for entry in distribution],
        "details": [_count_detail(entry.count, entry.percentage) for entry in distribution],
        "highlight": highlight,
        "horizontal": len(distribution) >= _HORIZONTAL_FROM_OPTIONS,
        "axisTitle": _("Answers"),
        "min": None,
        "max": None,
    }


def comparison_chart(
    items: Sequence[Option],
    comparison: Sequence[MatrixItemMean],
    scale: Scale,
    title: str,
) -> ChartSpec:
    """Mean per matrix item on the scale of the question (an item without answers has no bar)."""
    return {
        "title": title,
        "labels": [option_label(items, entry.item_id) for entry in comparison],
        "values": [entry.mean for entry in comparison],
        "details": [
            f"{mean_text(entry.mean)} ({_('%(count)s answers') % {'count': format_number(entry.answered)}})"
            for entry in comparison
        ],
        "highlight": None,
        "horizontal": True,
        "axisTitle": _("Mean"),
        "min": scale.min,
        "max": scale.max,
    }
