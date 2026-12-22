"""Tiny SVG chart helpers (standard library only, no JavaScript).

Each chart is drawn twice, once for wide screens and once for phones, so the
text stays readable at both sizes; CSS shows one of the two. Colours live in
assets/style.css (classes), so the page works in light and dark mode under a
strict Content-Security-Policy.
"""
from __future__ import annotations

import datetime as dt
import html
import math

WIDE = {"w": 900, "h": 370, "font": 13, "left": 64, "right": 18, "top": 30, "bottom": 50, "kind": "wide"}
NARROW = {"w": 360, "h": 330, "font": 14, "left": 50, "right": 12, "top": 30, "bottom": 54, "kind": "narrow"}
TYPE_CLASS = {"remote": "c1", "npm": "c2", "pypi": "c3", "oci": "c4", "mcpb": "c5", "other": "c6"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

e = html.escape


def nice_ticks(vmax: float, n: int = 5) -> list[float]:
    if vmax <= 0:
        return [0, 1]
    raw = vmax / n
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if step >= raw:
            break
    top = math.ceil(vmax / step) * step
    k = int(round(top / step))
    return [round(i * step, 10) for i in range(k + 1)]


def num(v: float, unit: str = "") -> str:
    if unit == "%":
        return f"{v:g} %"
    if abs(v) >= 1000:
        if abs(v) >= 1_000_000:
            return f"{v / 1_000_000:g}M"
        return f"{v / 1000:g}k"
    return f"{v:g}"


def _frame(L, ticks, y_of, unit, x_axis_svg, y_label):
    f = L["font"]
    out = []
    for t in ticks:
        y = y_of(t)
        out.append(f'<line class="grid" x1="{L["left"]}" x2="{L["w"] - L["right"]}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(f'<text class="tick" x="{L["left"] - 6}" y="{y + f * 0.35:.1f}" text-anchor="end" '
                   f'font-size="{f}">{e(num(t, unit))}</text>')
    base = y_of(0)
    out.append(f'<line class="axis" x1="{L["left"]}" x2="{L["w"] - L["right"]}" y1="{base:.1f}" y2="{base:.1f}"/>')
    if y_label:
        out.append(f'<text class="tick ytitle" x="4" y="{f + 2}" font-size="{f}">{e(y_label)}</text>')
    out.append(x_axis_svg)
    return "".join(out)


def _date_axis(L, xs, x_of):
    """Month-start ticks, thinned so labels never collide."""
    f = L["font"]
    span = (L["w"] - L["left"] - L["right"])
    months = []
    d = dt.date(xs[0].year, xs[0].month, 1)
    if d < xs[0]:
        d = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    while d <= xs[-1]:
        months.append(d)
        d = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    label_w = f * 4.2
    per_month = span / max(1, (xs[-1] - xs[0]).days) * 30.4
    step = 1
    for s in (1, 2, 3, 4, 6, 12):
        step = s
        if per_month * s >= label_w * 1.25:
            break
    out = []
    y0 = L["h"] - L["bottom"]
    shown = [m for m in months if (m.month - 1) % step == 0]
    for m in shown:
        x = x_of(m)
        lab = MONTHS[m.month - 1] if m.month != 1 else str(m.year)
        if m == shown[0] and m.month != 1:
            lab = f"{MONTHS[m.month - 1]} {m.year}" if per_month * step >= label_w * 1.9 else MONTHS[m.month - 1]
        out.append(f'<line class="axis" x1="{x:.1f}" x2="{x:.1f}" y1="{y0}" y2="{y0 + 4}"/>')
        out.append(f'<text class="tick" x="{x:.1f}" y="{y0 + f + 6}" text-anchor="middle" font-size="{f}">{e(lab)}</text>')
    return "".join(out)


def _svg(L, body, title, cid):
    tid = f"{cid}-{L['kind']}-t"
    return (f'<svg class="chart {L["kind"]}" viewBox="0 0 {L["w"]} {L["h"]}" role="img" '
            f'aria-labelledby="{tid}" preserveAspectRatio="xMidYMid meet">'
            f'<title id="{tid}">{e(title)}</title>{body}</svg>')


def _y_scale(L, ymax):
    ticks = nice_ticks(ymax)
    top = ticks[-1] or 1
    h = L["h"] - L["top"] - L["bottom"]
    return ticks, (lambda v: L["top"] + h * (1 - v / top))


def _x_dates(L, xs):
    d0 = xs[0]
    days = max(1, (xs[-1] - xs[0]).days + 1)
    span = L["w"] - L["left"] - L["right"]
    return (lambda d: L["left"] + span * ((d - d0).days + 0.5) / days), span / days


def bars_by_date(L, xs, ys, *, title, cid, y_label="", unit="", y_max=None):
    ticks, y_of = _y_scale(L, y_max or max(ys))
    x_of, bw = _x_dates(L, xs)
    w = max(bw * 0.85, 0.6)
    base = y_of(0)
    bars = []
    for d, v in zip(xs, ys):
        if v:
            y = y_of(v)
            bars.append(f'<rect class="c1" x="{x_of(d) - w / 2:.2f}" y="{y:.2f}" width="{w:.2f}" '
                        f'height="{base - y:.2f}"><title>{d.isoformat()}: {v:,}</title></rect>')
    return _svg(L, _frame(L, ticks, y_of, unit, _date_axis(L, xs, x_of), y_label) + "".join(bars), title, cid)


def line_by_date(L, xs, ys, *, title, cid, y_label="", unit="", y_max=None):
    vals = [v for v in ys if v is not None]
    ticks, y_of = _y_scale(L, y_max or max(vals))
    x_of, _ = _x_dates(L, xs)
    segs, cur = [], []
    for d, v in zip(xs, ys):
        if v is None:
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(f"{x_of(d):.2f},{y_of(v):.2f}")
    if cur:
        segs.append(cur)
    lines = "".join(f'<polyline class="line s1" points="{" ".join(s)}"/>' for s in segs)
    # one invisible hover target per week keeps the page light
    marks = []
    for i, (d, v) in enumerate(zip(xs, ys)):
        if v is not None and (i % 7 == 0 or i == len(xs) - 1):
            marks.append(f'<circle class="hit" cx="{x_of(d):.2f}" cy="{y_of(v):.2f}" r="3">'
                         f'<title>{d.isoformat()}: {v:,}{(" " + unit) if unit else ""}</title></circle>')
    last = [(d, v) for d, v in zip(xs, ys) if v is not None][-1]
    end = (f'<circle class="dot s1" cx="{x_of(last[0]):.2f}" cy="{y_of(last[1]):.2f}" r="3.5"/>')
    return _svg(L, _frame(L, ticks, y_of, unit, _date_axis(L, xs, x_of), y_label) + lines + "".join(marks) + end,
                title, cid)


def stacked_bars(L, labels, series, *, title, cid, y_label="", unit="", y_max=None):
    totals = [sum(series[k][i] for k in series) for i in range(len(labels))]
    ticks, y_of = _y_scale(L, y_max or max(totals))
    f = L["font"]
    span = L["w"] - L["left"] - L["right"]
    n = len(labels)
    bw = span / n
    out = []
    for i, lab in enumerate(labels):
        x = L["left"] + bw * i + bw * 0.12
        acc = 0
        for k, vals in series.items():
            v = vals[i]
            if not v:
                continue
            y1, y2 = y_of(acc + v), y_of(acc)
            out.append(f'<rect class="{TYPE_CLASS.get(k, "c6")}" x="{x:.2f}" y="{y1:.2f}" width="{bw * 0.76:.2f}" '
                       f'height="{y2 - y1:.2f}"><title>{lab} {k}: {v:,}</title></rect>')
            acc += v
    # x labels: "Sep" style, year on January and on the first bar
    step = 1
    while bw * step < f * 3.4:
        step += 1
    xl = []
    y0 = L["h"] - L["bottom"]
    for i, lab in enumerate(labels):
        if i % step:
            continue
        yy, mm = lab.split("-")
        t = MONTHS[int(mm) - 1]
        xl.append(f'<text class="tick" x="{L["left"] + bw * (i + 0.5):.1f}" y="{y0 + f + 6}" text-anchor="middle" '
                  f'font-size="{f}">{t}</text>')
        if mm == "01" or i == 0:
            xl.append(f'<text class="tick" x="{L["left"] + bw * (i + 0.5):.1f}" y="{y0 + 2 * f + 14}" '
                      f'text-anchor="middle" font-size="{f}">{yy}</text>')
    L2 = dict(L)
    return _svg(L2, _frame(L, ticks, y_of, unit, "".join(xl), y_label) + "".join(out), title, cid)


def legend(keys) -> str:
    items = "".join(f'<li><span class="sw {TYPE_CLASS.get(k, "c6")}"></span>{e(k)}</li>' for k in keys)
    return f'<ul class="legend">{items}</ul>'


def dual(fn, *args, title, cid, caption="", legend_keys=None, table="", **kw) -> str:
    wide = fn(WIDE, *args, title=title, cid=cid, **kw)
    narrow = fn(NARROW, *args, title=title, cid=cid, **kw)
    lg = legend(legend_keys) if legend_keys else ""
    cap = f'<p class="small">{caption}</p>' if caption else ""
    return (f'<figure class="card" id="{cid}" data-chart="{cid}"><figcaption>{e(title)}</figcaption>'
            f'{lg}{wide}{narrow}{cap}</figure>{table}')


def hbars(items, *, title, cid, total, caption="", table=""):
    """Horizontal bars with value labels; one responsive SVG is enough."""
    W, row, f, left, right = 360, 34, 14, 62, 112
    H = row * len(items) + 10
    vmax = max(v for _, v in items) or 1
    span = W - left - right
    out = []
    for i, (k, v) in enumerate(items):
        y = 6 + i * row
        w = span * v / vmax
        p = f"{100 * v / total:.1f} %" if total else ""
        out.append(f'<text class="tick" x="{left - 8}" y="{y + row * 0.55:.1f}" text-anchor="end" font-size="{f}">{e(k)}</text>')
        out.append(f'<rect class="{TYPE_CLASS.get(k, "c6")}" x="{left}" y="{y + 5}" width="{w:.2f}" height="{row - 12}">'
                   f'<title>{k}: {v:,} ({p})</title></rect>')
        out.append(f'<text class="label" x="{left + w + 6:.1f}" y="{y + row * 0.55:.1f}" font-size="{f}">{v:,} · {p}</text>')
    svg = (f'<svg class="chart hb" viewBox="0 0 {W} {H}" role="img" aria-labelledby="{cid}-t">'
           f'<title id="{cid}-t">{e(title)}</title>{"".join(out)}</svg>')
    cap = f'<p class="small">{caption}</p>' if caption else ""
    return (f'<figure class="card" id="{cid}" data-chart="{cid}"><figcaption>{e(title)}</figcaption>'
            f'{svg}{cap}</figure>{table}')
