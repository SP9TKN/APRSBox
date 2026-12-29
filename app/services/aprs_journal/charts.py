"""Charts of the APRS journal as SVG (the user, 2026-11-25): stations a day on 2 m and LoRa (and 70 cm FM since
2026-12-29), where the stations transmit today, the traffic through the day (the whole network), the month day by day
and the month as a calendar.

Plain SVG strings, no Qt: the background service puts them into the saved HTML page, the window draws the same SVG
with QSvgRenderer. SVG Tiny 1.2 only (what QSvgRenderer reads): explicit attributes, no CSS.

Dataviz conventions as the app's native charts (app/desktop/widgets/charts.py): the validated series hues in fixed
order - 2 m blue, LoRa orange, internet aqua, 70 cm FM yellow (the colour follows the system, never the rank) - and a
neutral ink for "the whole network"; 2 px lines, rounded data ends anchored to the baseline, 2 px surface gaps between
stacked segments, a recessive hairline grid, one y axis, a legend for two or more series, text in text colours. Every
mark carries a <title> for the hover of a web browser.
"""

from __future__ import annotations

import calendar
import html
import math
from typing import Any

from app.services.aprs_journal import periods

FONT = "Segoe UI"
# The validated categorical slots of app/desktop/widgets/charts.py (dark, light): blue, orange, aqua, yellow. 70 cm
# FM (2026-12-29) takes the fourth slot and is drawn after the internet, so neighbours in a stacked bar or a legend
# stay the validated adjacent pairs (blue-orange, orange-aqua, aqua-yellow).
SERIES = {"2m": ("#3987e5", "#2a78d6"), "lora": ("#d95926", "#eb6834"), "net": ("#199e70", "#1baf7a"),
          "uhf": ("#c98500", "#eda100")}
SYSTEM_ORDER = ("2m", "lora", "net", "uhf")
NAMES = {"2m": "2 m", "lora": "LoRa 70 cm", "net": "internet (APRS-IS)", "uhf": "70 cm FM"}
SHORT_NAMES = {"2m": "2 m", "lora": "LoRa", "net": "internet", "uhf": "70 cm FM"}
WEEKDAYS = ("pn", "wt", "śr", "cz", "pt", "so", "nd")
WIDTH = 640
# The traffic through the day (the user, 2026-12-05): grid lines every 250 and numbers every 500 at about 3000 frames
# an hour, so the chart grew from 200 to 260 px (the user: at most 1/3 taller).
HOURLY_HEIGHT = 260
HOURLY_LINE_PX = 14  # grid lines no closer than this
HOURLY_LABEL_PX = 13  # room above the highest column for its number


# ------------------------------------------------------------------------------------------------ colours
def _rgb(color: str) -> tuple[int, int, int]:
    text = color.lstrip("#")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _mix(base: str, other: str, share: float) -> str:
    a, b = _rgb(base), _rgb(other)
    return "#" + "".join(f"{round(x + (y - x) * share):02x}" for x, y in zip(a, b))


def _luminance(color: str) -> float:
    def channel(value: int) -> float:
        value_f = value / 255
        return value_f / 12.92 if value_f <= 0.04045 else ((value_f + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def theme(dark: bool, *, surface: str | None = None, text: str | None = None, muted: str | None = None) -> dict[str, Any]:
    """The colours of one chart surface (the window passes its own surface and text colours)."""
    base = ({"surface": "#0d1117", "text": "#e6edf3", "muted": "#9aa7b4"} if dark else
            {"surface": "#ffffff", "text": "#1f2328", "muted": "#59636e"})
    base.update({key: value for key, value in (("surface", surface), ("text", text), ("muted", muted)) if value})
    result: dict[str, Any] = dict(base)
    result["grid"] = _mix(base["surface"], base["text"], 0.14)
    result["empty"] = _mix(base["surface"], base["text"], 0.06)
    result["ink"] = _mix(base["surface"], base["text"], 0.55)  # the whole network: neutral, no system's hue
    result.update({system: pair[0] if dark else pair[1] for system, pair in SERIES.items()})
    result["ramp"] = [_mix(base["surface"], result["2m"], share) for share in (0.22, 0.4, 0.58, 0.78, 1.0)]
    result["dark"] = dark
    return result


# ------------------------------------------------------------------------------------------------ helpers
def _e(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _text(x: float, y: float, content: str, color: str, *, size: int = 11, anchor: str = "start",
          weight: str = "normal") -> str:
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
            f'fill="{color}" text-anchor="{anchor}">{_e(content)}</text>')


def _svg(width: int, height: int, body: list[str]) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" version="1.2" baseProfile="tiny" width="{width}" '
            f'height="{height}" viewBox="0 0 {width} {height}">' + "".join(body) + "</svg>")


def _number(value: float) -> str:
    whole = int(round(value))
    return f"{whole:,}".replace(",", " ") if abs(whole) >= 10000 else str(whole)


def nice_ticks(maximum: float, count: int = 4) -> list[float]:
    if maximum <= 0 or not math.isfinite(maximum):
        return [0.0, 1.0]
    raw_step = maximum / max(1, count)
    magnitude = 10 ** math.floor(math.log10(raw_step))
    step = magnitude
    for factor in (1, 2, 2.5, 5, 10):
        step = factor * magnitude
        if step >= raw_step:
            break
    top = math.ceil(maximum / step) * step
    ticks, value = [], 0.0
    while value <= top + step * 0.001:
        ticks.append(round(value, 10))
        value += step
    return ticks


def fine_ticks(maximum: float, height: float, *, min_gap: float = HOURLY_LINE_PX,
               headroom: float = HOURLY_LABEL_PX) -> tuple[list[float], float]:
    """Grid lines as dense as fit (no closer than min_gap px; steps 1, 2.5, 5 x 10^n, whole numbers) and the step of
    the numbers (every other line); the top just above the maximum, with room for the maximum's own number. About
    3000 frames an hour on 212 px: lines every 250, numbers every 500, the top 3500 (the user, 2026-12-05)."""
    if maximum <= 0 or not math.isfinite(maximum):
        return [0.0, 1.0], 1.0
    raw_step = maximum / max(1, int(height // min_gap) - 1)  # one line spare for the headroom
    magnitude = 10 ** math.floor(math.log10(raw_step))
    step = magnitude
    for factor in (1, 2.5, 5, 10):
        step = factor * magnitude
        if step >= raw_step:
            break
    step = max(step, 1.0)
    top = math.ceil(maximum / step) * step
    if (top - maximum) / top * height < headroom:
        top += step
    return [round(index * step, 10) for index in range(round(top / step) + 1)], step * 2


def _column(x: float, y: float, width: float, height: float, color: str, radius: float = 4.0, title: str = "") -> str:
    """A column with a rounded top (the data end) standing square on the baseline."""
    radius = max(0.0, min(radius, width / 2, height))
    bottom = y + height
    path = (f"M{x:.1f},{bottom:.1f} V{y + radius:.1f} Q{x:.1f},{y:.1f} {x + radius:.1f},{y:.1f} "
            f"H{x + width - radius:.1f} Q{x + width:.1f},{y:.1f} {x + width:.1f},{y + radius:.1f} V{bottom:.1f} Z")
    hover = f"<title>{_e(title)}</title>" if title else ""
    return f'<path d="{path}" fill="{color}">{hover}</path>'


def _grid(th: dict[str, Any], left: float, right: float, top: float, height: float, ticks: list[float],
          label_step: float | None = None) -> list[str]:
    """Hairline grid with numbers; label_step: numbers only on its multiples, the lines between them fainter."""
    body = []
    top_value = ticks[-1] or 1.0
    for tick in ticks:
        y = top + height - tick / top_value * height
        labelled = label_step is None or abs(tick / label_step - round(tick / label_step)) < 1e-6
        color = th["grid"] if labelled else _mix(th["surface"], th["grid"], 0.7)
        body.append(f'<line x1="{left:.1f}" y1="{y:.1f}" x2="{right:.1f}" y2="{y:.1f}" stroke="{color}" '
                    f'stroke-width="1"/>')
        if labelled:
            body.append(_text(left - 6, y + 4, _number(tick), th["muted"], size=10, anchor="end"))
    return body


def _legend(th: dict[str, Any], x: float, y: float, systems: list[str], *, line: bool = False) -> list[str]:
    body = []
    for system in systems:
        if line:
            body.append(f'<line x1="{x:.1f}" y1="{y - 4:.1f}" x2="{x + 14:.1f}" y2="{y - 4:.1f}" stroke="{th[system]}" '
                        f'stroke-width="2" stroke-linecap="round"/>')
        else:
            body.append(f'<rect x="{x:.1f}" y="{y - 9:.1f}" width="10" height="10" rx="2" fill="{th[system]}"/>')
        body.append(_text(x + (19 if line else 14), y, NAMES[system], th["text"], size=11))
        x += (19 if line else 14) + 7 * len(NAMES[system]) + 18
    return body


# ------------------------------------------------------------------------------------------------ charts
def trend_svg(points: list[dict[str, Any]], th: dict[str, Any], width: int = WIDTH) -> str:
    """Stations a day on 2 m, on LoRa and (counted since 2026-12-29) on 70 cm FM: a line each over the last days, the
    last values named at the line ends. 70 cm FM has no value on the days before it was counted: its line starts later."""
    height, left, right, top, bottom = 230, 44, 104, 34, 26
    plot_w, plot_h = width - left - right, height - top - bottom
    days = [periods.date_of(point["day"]) for point in points]
    span = max(1, (days[-1] - days[0]).days)
    systems = ["2m", "lora"] + (["uhf"] if any("uhf" in p for p in points) else [])
    ticks = nice_ticks(max(int(p.get(system, 0)) for p in points for system in systems))
    top_value = ticks[-1] or 1.0

    def x_of(index: int) -> float:
        return left + (days[index] - days[0]).days / span * plot_w

    def y_of(value: float) -> float:
        return top + plot_h - value / top_value * plot_h

    body = _grid(th, left, left + plot_w, top, plot_h, ticks)
    step = max(1, round(len(points) / 6))
    for index in range(len(points)):
        if index in (0, len(points) - 1) or index % step == 0 and len(points) - 1 - index >= step:
            body.append(_text(x_of(index), height - 8, days[index].strftime("%d.%m"), th["muted"], size=10,
                              anchor="middle"))
    body += _legend(th, left, 14, systems, line=True)
    ends = []
    for system in systems:
        shown = [i for i, p in enumerate(points) if system in p]
        if not shown:
            continue
        if len(shown) > 1:
            coords = " ".join(f"{x_of(i):.1f},{y_of(int(points[i][system])):.1f}" for i in shown)
            body.append(f'<polyline points="{coords}" fill="none" stroke="{th[system]}" stroke-width="2" '
                        f'stroke-linejoin="round" stroke-linecap="round"/>')
        last = shown[-1]
        body.append(f'<circle cx="{x_of(last):.1f}" cy="{y_of(int(points[last][system])):.1f}" r="4" '
                    f'fill="{th[system]}" stroke="{th["surface"]}" stroke-width="2"/>')
        ends.append([y_of(int(points[last][system])), system, int(points[last][system])])
        for i in shown:
            body.append(f'<circle cx="{x_of(i):.1f}" cy="{y_of(int(points[i][system])):.1f}" r="7" fill="#000000" '
                        f'fill-opacity="0"><title>{_e(days[i].strftime("%d.%m"))}: {_e(NAMES[system])} '
                        f'{int(points[i][system])}</title></circle>')
    ends.sort()
    for _round in range(len(ends)):  # end labels must not sit on each other: at least 14 px apart
        for index in range(1, len(ends)):
            if ends[index][0] - ends[index - 1][0] < 14:
                middle = (ends[index][0] + ends[index - 1][0]) / 2
                ends[index - 1][0], ends[index][0] = middle - 7, middle + 7
    for y, system, value in ends:
        body.append(_text(left + plot_w + 10, y + 4, f"{SHORT_NAMES[system]} {value}", th["text"], size=11))
    return _svg(width, height, body)


def share_svg(primary: dict[str, int], th: dict[str, Any], width: int = WIDTH) -> str:
    """Where the stations transmit today, each counted once (its main system): one bar split into the systems."""
    bar_y, bar_h, gap = 4, 26, 2
    parts = [(system, int(primary.get(system) or 0)) for system in SYSTEM_ORDER if int(primary.get(system) or 0) > 0]
    total = sum(value for _system, value in parts) or 1
    usable = width - gap * (len(parts) - 1)
    body, x = [], 0.0
    for system, value in parts:
        segment = usable * value / total
        share = round(100 * value / total)
        body.append(f'<rect x="{x:.1f}" y="{bar_y}" width="{max(1.0, segment):.1f}" height="{bar_h}" rx="4" '
                    f'fill="{th[system]}"><title>{_e(NAMES[system])}: {value} ({share}%)</title></rect>')
        x += segment + gap
    x, row = 0.0, 0
    for system, value in parts:
        label = f"{NAMES[system]}: {value} ({round(100 * value / total)}%)"
        needed = 14 + 6.6 * len(label)
        if x > 0 and x + needed > width:  # four systems do not fit in one line of labels (2026-12-29)
            x, row = 0.0, row + 1
        y = bar_y + bar_h + 16 + 18 * row
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="10" height="10" rx="2" fill="{th[system]}"/>')
        body.append(_text(x + 14, y + 9, label, th["text"], size=11))
        x += needed + 20
    return _svg(width, 74 + 18 * row, body)


def hourly_svg(hourly: dict[str, Any], th: dict[str, Any], width: int = WIDTH) -> str:
    """Frames of the whole network in each hour of the period (counted once, every system together)."""
    height, left, right, top, bottom = HOURLY_HEIGHT, 44, 10, 22, 26
    plot_w, plot_h = width - left - right, height - top - bottom
    labels, counts = list(hourly["labels"]), [int(v) for v in hourly["counts"]]
    shown = max(1, min(len(counts), int(hourly.get("until") or len(counts))))
    ticks, label_step = fine_ticks(max(counts[:shown]) or 1, plot_h)
    top_value = ticks[-1] or 1.0
    body = _grid(th, left, left + plot_w, top, plot_h, ticks, label_step)
    slot = plot_w / len(counts)
    bar = max(3.0, slot - 2)
    peak = max(range(shown), key=lambda index: counts[index])
    for index in range(len(counts)):
        x = left + index * slot + (slot - bar) / 2
        if index % 3 == 0:
            body.append(_text(x + bar / 2, height - 8, labels[index], th["muted"], size=10, anchor="middle"))
        if index >= shown or counts[index] <= 0:
            continue
        h = counts[index] / top_value * plot_h
        following = labels[index + 1] if index + 1 < len(labels) else labels[0]
        body.append(_column(x, top + plot_h - h, bar, h, th["ink"],
                            title=f"{labels[index]}:00–{following}:00: {counts[index]} ramek"))
    if counts[peak] > 0:
        h = counts[peak] / top_value * plot_h
        x = left + peak * slot + slot / 2
        body.append(_text(x, top + plot_h - h - 5, _number(counts[peak]), th["text"], size=10, anchor="middle"))
    return _svg(width, height, body)


def month_days_svg(month: str, days: list[dict[str, Any]], th: dict[str, Any], width: int = WIDTH) -> str:
    """Stations day by day through the month, split into the systems (each station once, by its main system)."""
    height, left, right, top, bottom = 220, 44, 10, 34, 26
    plot_w, plot_h = width - left - right, height - top - bottom
    year, number = (int(part) for part in month.split("-"))
    length = calendar.monthrange(year, number)[1]
    by_day = {periods.date_of(item["day"]).day: item for item in days}

    def total(item: dict[str, Any]) -> int:
        primary = item.get("primary") or {}
        return sum(int(primary.get(system) or 0) for system in SYSTEM_ORDER) if primary else int(item.get("stations") or 0)

    ticks = nice_ticks(max([total(item) for item in days] or [1]))
    top_value = ticks[-1] or 1.0
    body = _grid(th, left, left + plot_w, top, plot_h, ticks)
    body += _legend(th, left, 14, list(SYSTEM_ORDER))
    slot = plot_w / length
    bar = max(3.0, slot - 3)
    for day in range(1, length + 1):
        x = left + (day - 1) * slot + (slot - bar) / 2
        if day in (1, 5, 10, 15, 20, 25, length):
            body.append(_text(x + bar / 2, height - 8, str(day), th["muted"], size=10, anchor="middle"))
        item = by_day.get(day)
        if not item or total(item) <= 0:
            continue
        primary = item.get("primary") or {}
        segments = [(system, int(primary.get(system) or 0)) for system in SYSTEM_ORDER] if primary else \
            [("ink", int(item.get("stations") or 0))]
        segments = [(system, value) for system, value in segments if value > 0]
        title = f"{day:02d}.{number:02d}: {total(item)} stacji" + (
            " (" + ", ".join(f"{SHORT_NAMES[s]} {v}" for s, v in segments if s != "ink") + ")" if primary else "")
        base = top + plot_h
        for index, (system, value) in enumerate(segments):
            h = value / top_value * plot_h
            last = index == len(segments) - 1
            drawn = h if last else max(0.5, h - 2)  # a 2 px surface gap between stacked segments
            if last:
                body.append(_column(x, base - h, bar, drawn, th[system], title=title))
            else:
                body.append(f'<rect x="{x:.1f}" y="{base - h + 2:.1f}" width="{bar:.1f}" height="{drawn:.1f}" '
                            f'fill="{th[system]}"><title>{_e(title)}</title></rect>')
            base -= h
    return _svg(width, height, body)


def calendar_size(month: str) -> tuple[int, int]:
    year, number = (int(part) for part in month.split("-"))
    first, length = calendar.monthrange(year, number)
    weeks = math.ceil((first + length) / 7)
    return 7 * 44 + 6 * 4 + 2, 22 + weeks * 34 + 34


def calendar_svg(month: str, days: list[dict[str, Any]], th: dict[str, Any]) -> str:
    """The month as a calendar: the darker the day, the more stations were on the air."""
    year, number = (int(part) for part in month.split("-"))
    first, length = calendar.monthrange(year, number)
    width, height = calendar_size(month)
    cell_w, cell_h, gap, top = 44, 30, 4, 22
    values = {periods.date_of(item["day"]).day: int(item.get("stations") or 0) for item in days}
    biggest = max(values.values() or [0]) or 1
    smallest = min(values.values() or [0])
    # The scale runs from the month's quietest day to its busiest (a scale from zero paints every ordinary day the
    # same dark colour); the legend says the range.

    def step_of(value: int) -> int:
        if biggest <= smallest:
            return 3
        return 1 + min(4, int((value - smallest) / (biggest - smallest) * 5))

    body = []
    for column, name in enumerate(WEEKDAYS):
        body.append(_text(1 + column * (cell_w + gap) + cell_w / 2, 14, name, th["muted"], size=10, anchor="middle"))
    for day in range(1, length + 1):
        slot = first + day - 1
        x, y = 1 + (slot % 7) * (cell_w + gap), top + (slot // 7) * (cell_h + gap)
        value = values.get(day)
        if value:
            fill = th["ramp"][step_of(value) - 1]
            ink = "#ffffff" if _luminance(fill) < 0.32 else "#1f2328"
            body.append(f'<rect x="{x}" y="{y}" width="{cell_w}" height="{cell_h}" rx="4" fill="{fill}">'
                        f'<title>{day:02d}.{number:02d}: {value} stacji</title></rect>')
            body.append(_text(x + 5, y + 12, str(day), ink, size=10))
            body.append(_text(x + cell_w - 5, y + 25, str(value), ink, size=10, anchor="end", weight="bold"))
        else:
            body.append(f'<rect x="{x}" y="{y}" width="{cell_w}" height="{cell_h}" rx="4" fill="{th["empty"]}" '
                        f'stroke="{th["grid"]}" stroke-width="1"/>')
            body.append(_text(x + 5, y + 12, str(day), th["muted"], size=10))
    legend_y = height - 12
    body.append(_text(1, legend_y, f"mniej ({smallest})", th["muted"], size=10))
    left = 8 + 6 * len(f"mniej ({smallest})")
    for index, color in enumerate(th["ramp"]):
        body.append(f'<rect x="{left + index * 16}" y="{legend_y - 9}" width="12" height="10" rx="2" fill="{color}"/>')
    body.append(_text(left + 5 * 16 + 4, legend_y, f"więcej ({biggest} stacji)", th["muted"], size=10))
    return _svg(width, height, body)


# ------------------------------------------------------------------------------------------------ dispatch
def chart_size(chart: dict[str, Any], width: int = WIDTH) -> tuple[int, int]:
    """The chart's size; width: the app's window draws the charts as wide as its text (the calendar keeps its own)."""
    kind = chart.get("id")
    if kind == "calendar":
        return calendar_size(str((chart.get("data") or {}).get("month")))
    return width, {"trend": 230, "share": 74, "hourly": HOURLY_HEIGHT, "month_days": 220}.get(str(kind), 200)


def chart_svg(chart: dict[str, Any], th: dict[str, Any], width: int = WIDTH) -> str:
    kind, data = chart.get("id"), chart.get("data")
    if kind == "trend":
        return trend_svg(list(data), th, width)
    if kind == "share":
        return share_svg(dict(data), th, width)
    if kind == "hourly":
        return hourly_svg(dict(data), th, width)
    if kind == "month_days":
        return month_days_svg(str(data["month"]), list(data["days"]), th, width)
    if kind == "calendar":
        return calendar_svg(str(data["month"]), list(data["days"]), th)
    raise ValueError(f"unknown chart {kind!r}")
