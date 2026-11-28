"""Presentation helpers for the analytics pages: chart specifications and labels of snapshot content.

A chart specification is a plain dictionary that the page passes to
`static/js/analytics-charts.js` in a `data-chart` attribute. It holds only
texts that are already translated and formatted, so the script needs no
knowledge of languages or number formats.
"""

from collections.abc import Sequence
from typing import Final
from typing import Optional
from typing import cast

from app.schemas.questionnaire import Option
from app.schemas.questionnaire import Scale
from app.services.analytics import MatrixItemMean
from app.services.analytics import MatrixItemResult
from app.services.analytics import OptionCount
from app.services.analytics import ScaleStats
from app.services.analytics import ValueCount
from app.services.localization import format_number
from app.services.localization import format_percent
from app.services.localization import gettext as _
from app.services.localization import ngettext

type ChartSpec = dict[str, object]
type Shape = dict[str, object]
type SvgChart = dict[str, object]

_PERCENT_DECIMALS = 1
_MEAN_DECIMALS = 2
_HORIZONTAL_FROM_OPTIONS = 6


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


def scale_chart(stats: ScaleStats, title: str, scale: Optional[Scale] = None) -> ChartSpec:
    """Distribution over every value of a rating scale, with counts.

    With the scale, the print view labels a value with its meaning, for example `1 · Poor`.
    """
    return {
        "title": title,
        "labels": [
            _value_caption(scale, entry.value) if scale is not None else str(entry.value)
            for entry in stats.distribution
        ],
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


# Server-side SVG charts of the print view. Lengths are user units of a viewBox that is `_SVG_WIDTH` wide;
# the page scales the drawing to its column, so one unit is about a third of a millimetre on paper.
# Only SVG presentation attributes are used (no inline styles), so the charts need no CSP exception.

_SVG_WIDTH: Final = 240
_FONT_SIZE: Final = 8
_CHAR_WIDTH: Final = 4.4
_VALUE_TEXT_WIDTH: Final = 52
_MEAN_TEXT_WIDTH: Final = 78
_INLINE_LABEL_CHARS: Final = 26
_MAX_LABEL_CHARS: Final = 54
_INLINE_ROW: Final = 11
_STACKED_ROW: Final = 21
_BAR_COLOR: Final = "#3b6ea5"
_HIGHLIGHT_COLOR: Final = "#1b7a46"
_TEXT_COLOR: Final = "#000"
_LIGHT_END: Final = (219, 231, 243)
_DARK_END: Final = (31, 78, 121)


def _value_caption(scale: Scale, value: int) -> str:
    meaning: Final = scale_value_label(scale, value)
    return f"{value} · {meaning}" if meaning else str(value)


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _text(
    x: float, y: float, text: str, *, anchor: str = "start", fill: str = _TEXT_COLOR, bold: bool = False
) -> Shape:
    return {
        "tag": "text",
        "x": round(x, 1),
        "y": round(y, 1),
        "text": text,
        "anchor": anchor,
        "fill": fill,
        "bold": bold,
    }


def _rect(x: float, y: float, width: float, height: float, fill: str) -> Shape:
    return {"tag": "rect", "x": round(x, 1), "y": round(y, 1), "width": round(width, 1), "height": height, "fill": fill}


def _svg(title: str, summary: str, shapes: list[Shape], height: float) -> SvgChart:
    return {
        "title": title,
        "aria": f"{title}: {summary}",
        "width": _SVG_WIDTH,
        "height": round(height),
        "shapes": shapes,
    }


def bar_chart_svg(spec: ChartSpec) -> SvgChart:
    """Horizontal bars from a chart specification (counts per label), each with its count and share as text.

    Short labels sit left of their bar; long labels get their own line above it. The bar length is relative
    to the largest value.
    """
    labels: Final = [str(label) for label in cast("list[object]", spec["labels"])]
    values: Final = [float(cast("int", value)) for value in cast("list[object]", spec["values"])]
    details: Final = [str(detail) for detail in cast("list[object]", spec["details"])]
    highlight: Final = spec.get("highlight")
    upper: Final = max(values, default=0.0)
    marks: Final = [
        f"{label} {_('(desired answer)')}" if index == highlight else label for index, label in enumerate(labels)
    ]
    inline: Final = max((len(label) for label in marks), default=0) <= _INLINE_LABEL_CHARS
    label_width: Final = round(max((len(label) for label in marks), default=0) * _CHAR_WIDTH + 4) if inline else 0
    track: Final = _SVG_WIDTH - label_width - _VALUE_TEXT_WIDTH
    shapes: list[Shape] = []
    y = 0.0
    for index, (label, value, detail) in enumerate(zip(marks, values, details, strict=True)):
        fill = _HIGHLIGHT_COLOR if index == highlight else _BAR_COLOR
        bold = index == highlight
        if inline:
            bar_y, text_y, pitch = y + 1, y + 7.5, _INLINE_ROW
            shapes.append(_text(0, text_y, label, bold=bold))
        else:
            bar_y, text_y, pitch = y + 10, y + 16.5, _INLINE_ROW + 9
            shapes.append(_text(0, y + 7, _shorten(label, _MAX_LABEL_CHARS), bold=bold))
        width = value / upper * track if upper > 0 else 0.0
        if width > 0:
            shapes.append(_rect(label_width, bar_y, max(width, 1.0), 7, fill))
        shapes.append(_text(label_width + max(width, 0.0) + 3, text_y, detail, bold=bold))
        y += pitch
    summary: Final = "; ".join(f"{label}: {detail}" for label, detail in zip(marks, details, strict=True))
    return _svg(str(spec["title"]), summary, shapes, y)


def _segment_color(index: int, count: int) -> tuple[str, str]:
    """Fill and text color of the `index`-th of `count` rating values: light to dark, readable in grayscale."""
    position: Final = index / (count - 1) if count > 1 else 1.0
    red, green, blue = (round(a + (b - a) * position) for a, b in zip(_LIGHT_END, _DARK_END, strict=True))
    return f"#{red:02x}{green:02x}{blue:02x}", ("#fff" if position > 0.5 else _TEXT_COLOR)


def matrix_chart_svg(  # noqa: PLR0914
    items: Sequence[Option],
    rows: Sequence[MatrixItemResult],
    scale: Scale,
    title: str,
) -> SvgChart:
    """One stacked bar per matrix item: the share of each rating value, with its count, and the mean beside it."""
    values: Final[Sequence[ValueCount]] = rows[0].stats.distribution if rows else ()
    track: Final = _SVG_WIDTH - _MEAN_TEXT_WIDTH
    shapes: list[Shape] = []
    summaries: list[str] = []
    y = 0.0
    for row in rows:
        stats = row.stats
        label = option_label(items, row.item_id)
        answers_line = ngettext("%(count)s answer", "%(count)s answers", stats.answered) % {
            "count": format_number(stats.answered)
        }
        mean_line = _("Mean: %(value)s") % {"value": mean_text(stats.mean)}
        shapes.append(_text(0, y + 7, _shorten(label, _MAX_LABEL_CHARS - 12)))
        shapes.append(_text(_SVG_WIDTH, y + 7, answers_line, anchor="end"))
        x = 0.0
        for index, entry in enumerate(stats.distribution):
            if not entry.count:
                continue
            width = track * entry.count / stats.answered
            fill, text_fill = _segment_color(index, len(stats.distribution))
            shapes.append(_rect(x, y + 10, width, 8, fill))
            if width >= len(format_number(entry.count)) * _CHAR_WIDTH + 2:
                shapes.append(
                    _text(x + width / 2, y + 16.4, format_number(entry.count), anchor="middle", fill=text_fill)
                )
            x += width
        shapes.append(_text(track + 4, y + 16.4, mean_line, bold=True))
        distribution = ", ".join(f"{entry.value}: {format_number(entry.count)}" for entry in stats.distribution)
        summaries.append(f"{label}: {mean_line} ({distribution})")
        y += _STACKED_ROW
    legend_x = 0.0
    for index, entry in enumerate(values):
        fill, _text_fill = _segment_color(index, len(values))
        shapes.append(_rect(legend_x, y + 2, 7, 7, fill))
        caption = _shorten(str(entry.value), 3)
        shapes.append(_text(legend_x + 9, y + 8, caption))
        legend_x += 12 + len(caption) * _CHAR_WIDTH + 2
    return _svg(title, "; ".join(summaries), shapes, y + 11)
