"""将微信读书的阅读时长和完读数绘制成可嵌入 Markdown 的 SVG 图表。"""

from datetime import datetime
from io import StringIO

from matplotlib import font_manager, rc_context
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator


BACKGROUND = "#f7faf8"
INK = "#17352f"
MUTED = "#526d65"
GRID = "#d9e7e1"
TEAL = "#4a8f80"
GOLD = "#b78449"


def style_axis(axis, title, grid_axis):
    axis.set_title(title, loc="left", fontsize=14, fontweight="bold", color=INK, pad=13)
    axis.tick_params(length=0, colors=MUTED, pad=7, labelsize=10)
    axis.grid(axis=grid_axis, color=GRID, linewidth=0.8)
    axis.set_axisbelow(True)
    for spine in axis.spines.values():
        spine.set_visible(False)


def as_svg(figure):
    output = StringIO()
    figure.savefig(output, format="svg", metadata={"Date": None})
    return output.getvalue()


def hour_label(hours):
    if hours is None:
        return "—"
    return "<0.1" if 0 < hours < 0.1 else f"{hours:.1f}".removesuffix(".0")


def annual_figure(annual, titles):
    years, hours, finishes = [], [], []
    for year, stats in sorted(annual.items()):
        duration = stats.get("totalReadTime")
        count = (stats.get("shareInfo") or {}).get("finishReadingCount")
        if not any((duration, stats.get("readDays"), count)):
            continue
        years.append(str(year))
        hours.append(duration / 3600 if duration is not None else None)
        finishes.append(count)
    if not years:
        return None

    figure = Figure(figsize=(9.4, 3.6), facecolor=BACKGROUND)
    figure.subplots_adjust(left=0.10, right=0.96, bottom=0.15, top=0.86, wspace=0.16)
    left, right = figure.subplots(1, 2, sharey=True)
    for axis, title, color, values, labels in (
        (left, titles[0], TEAL, hours, [hour_label(value) for value in hours]),
        (right, titles[1], GOLD, finishes, [str(value) if value is not None else "—" for value in finishes]),
    ):
        axis.set_facecolor(BACKGROUND)
        style_axis(axis, title, "x")
        lengths = [value or 0 for value in values]
        bars = axis.barh(years, lengths, color=color, height=0.58)
        axis.bar_label(bars, labels=labels, padding=5, color=INK, fontsize=10)
        axis.set_xlim(0, max(1, max(lengths) * 1.23))
        axis.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    right.tick_params(axis="y", labelleft=False)
    return as_svg(figure)


def monthly_figure(statistics, now, title):
    hours_by_month = {}
    for bucket, seconds in (statistics.get("readTimes") or {}).items():
        month = datetime.fromtimestamp(int(bucket), now.tzinfo)
        if month.year == now.year and month.month <= now.month:
            hours_by_month[month.month] = seconds / 3600
    if not hours_by_month:
        return None

    months = list(range(1, now.month + 1))
    hours = [hours_by_month.get(month) for month in months]
    heights = [value or 0 for value in hours]
    peak = max(heights)
    colors = [INK if height == peak and peak else TEAL for height in heights]
    figure = Figure(figsize=(9.4, 3.3), facecolor=BACKGROUND)
    figure.subplots_adjust(left=0.09, right=0.96, bottom=0.20, top=0.85)
    axis = figure.subplots()
    axis.set_facecolor(BACKGROUND)
    style_axis(axis, title, "y")
    bars = axis.bar(months, heights, width=0.58, color=colors)
    axis.bar_label(bars, labels=[hour_label(value) for value in hours], padding=4, color=INK, fontsize=9)
    axis.set_xlim(0.5, len(months) + 0.5)
    axis.set_ylim(0, max(1, peak * 1.24))
    axis.set_xticks(months, [f"{month:02d}" for month in months])
    axis.yaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    return as_svg(figure)


def draw_charts(annual, now):
    available_fonts = {font.name for font in font_manager.fontManager.ttflist}
    chinese_font = next((font for font in (
        "PingFang SC", "Hiragino Sans GB", "Songti SC", "Noto Sans CJK SC",
        "Microsoft YaHei", "WenQuanYi Zen Hei"
    ) if font in available_fonts), None)
    titles = (("阅读时长（小时）", "读完书籍（本）", f"{now.year} 年每月阅读时长（小时）") if chinese_font
              else ("Reading time (hours)", "Books finished", f"{now.year} monthly reading time (hours)"))
    with rc_context({"font.family": [chinese_font or "DejaVu Sans"], "svg.hashsalt": "weread-charts"}):
        charts = {
            "annual": annual_figure(annual, titles),
            "monthly": monthly_figure(annual.get(now.year, {}), now, titles[2]),
        }
    return {name: svg for name, svg in charts.items() if svg is not None}
