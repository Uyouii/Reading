#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["matplotlib>=3.10,<4"]
# ///
"""通过微信读书 Skill 导出阅读图表、年度统计和已读完书单。"""

import argparse
from datetime import datetime, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
from typing import Optional
from urllib.parse import quote


DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "微信读书已读完书单.md"
SKILL_VERSION = "1.0.7"
KEYCHAIN_SERVICE = "com.tencent.weread.codex"
READING_TIMEZONE = timezone(timedelta(hours=8))


def load_api_key() -> str:
    key = os.environ.get("WEREAD_API_KEY", "").strip()
    if not key and sys.platform == "darwin":
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-a", os.environ["USER"],
             "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            key = result.stdout.strip()
    if not key:
        raise RuntimeError("请在当前进程的环境中设置 WEREAD_API_KEY。")
    return key


def request_gateway(connection: HTTPSConnection, key: str, api_name: str, **params) -> dict:
    body = json.dumps({"api_name": api_name, "skill_version": SKILL_VERSION, **params})
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}

    for attempt in range(3):
        if attempt:
            time.sleep(3 * attempt)
        try:
            connection.request("POST", "/api/agent/gateway", body, headers)
            response = connection.getresponse()
            raw = response.read()
        except (HTTPException, OSError):
            connection.close()
            if attempt == 2:
                raise RuntimeError(f"{api_name} 网络请求失败。") from None
            continue

        if response.status in (429, 502, 503, 504) and attempt < 2:
            retry_after = response.getheader("Retry-After")
            if retry_after is None:
                continue
            if retry_after.isdecimal() and int(retry_after) <= 30:
                time.sleep(int(retry_after))
                continue
        if response.status != 200:
            raise RuntimeError(f"{api_name} 返回 HTTP {response.status}，请稍后再试。")

        payload = json.loads(raw)
        if payload.get("errcode", 0) != 0:
            raise RuntimeError(f"{api_name} 返回微信读书错误码 {payload['errcode']}。")
        time.sleep(0.35)
        return payload.get("data", payload)


def finished_books(
    connection: HTTPSConnection, key: str, history: dict
) -> list[tuple[str, str, int]]:
    share = history.get("shareInfo") or {}
    book_ids = share.get("finishReadingBookIds")
    if book_ids is None and share.get("finishReadingCount") == 0:
        return []
    if not isinstance(book_ids, list):
        raise RuntimeError("微信读书没有返回历史已读完书目。")

    book_ids = list(dict.fromkeys(str(book_id) for book_id in book_ids))
    shelf = request_gateway(connection, key, "/shelf/sync")
    shelf_books = {str(book["bookId"]): book for book in shelf.get("books", [])}

    books = []
    total = len(book_ids)
    print(f"正在读取 {total} 本已读完书籍的日期…", file=sys.stderr, flush=True)
    for index, book_id in enumerate(book_ids, start=1):
        book = shelf_books.get(book_id)
        if not book or not book.get("title"):
            book = request_gateway(connection, key, "/book/info", bookId=book_id)
        details = request_gateway(connection, key, "/book/readinfo", bookId=book_id)
        finished_at = details.get("finishedDate") or 0
        if not finished_at:
            progress = request_gateway(connection, key, "/book/getprogress", bookId=book_id)
            finished_at = (progress.get("book") or {}).get("finishTime") or 0

        books.append((book.get("title") or f"书名暂不可用（{book_id}）",
                      book.get("author") or "—", finished_at))
        if index % 15 == 0 or index == total:
            print(f"已核对 {index}/{total} 本", file=sys.stderr, flush=True)
    return sorted(books, key=lambda book: book[2], reverse=True)


def annual_statistics(
    connection: HTTPSConnection, key: str, overall: dict, books: list[tuple[str, str, int]]
) -> dict[int, dict]:
    years = {
        datetime.fromtimestamp(int(bucket), READING_TIMEZONE).year
        for bucket in overall.get("readTimes") or {}
        if int(bucket) > 0
    }
    years.update(
        datetime.fromtimestamp(finished_at, READING_TIMEZONE).year
        for _, _, finished_at in books
        if finished_at
    )
    current_year = datetime.now(READING_TIMEZONE).year
    annual = {}
    for year in sorted(years, reverse=True):
        reference = 0 if year == current_year else int(
            datetime(year, 1, 2, tzinfo=READING_TIMEZONE).timestamp()
        )
        annual[year] = request_gateway(
            connection, key, "/readdata/detail", mode="annually", baseTime=reference
        )
    return annual


def markdown_text(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", " ".join(text.split()))


def format_duration(seconds) -> str:
    if seconds is None:
        return "—"
    if 0 < seconds < 60:
        return "不足 1 分钟"
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours:,} 小时 {minutes} 分钟" if hours else f"{minutes} 分钟"


def format_count(count) -> str:
    return "—" if count is None else f"{count:,}"


def render_markdown(
    books: list[tuple[str, str, int]], overall: dict, annual: dict[int, dict],
    charts: Optional[dict[str, str]] = None,
) -> str:
    charts = charts or {}
    rows_by_year = {}
    for title, author, finished_at in books:
        finished_on = datetime.fromtimestamp(finished_at, READING_TIMEZONE).date() if finished_at else None
        year = finished_on.year if finished_on else None
        date = finished_on.isoformat() if finished_on else "—"
        rows_by_year.setdefault(year, []).append(f"| {markdown_text(title)} | {markdown_text(author)} | {date} |")

    totals = [f"已读完 **{len(books):,} 本**"]
    if overall.get("totalReadTime") is not None:
        totals.append(f"累计阅读 **{format_duration(overall['totalReadTime'])}**")
    if overall.get("readDays") is not None:
        totals.append(f"有效阅读 **{overall['readDays']:,} 天**")
    date = datetime.now(READING_TIMEZONE).date().isoformat()
    lines = ["# 微信读书 · 阅读记录", "", " · ".join(totals), "", f"更新于 {date}", ""]

    annual_rows = []
    for year, statistics in annual.items():
        share = statistics.get("shareInfo") or {}
        duration = statistics.get("totalReadTime")
        days = statistics.get("readDays")
        read = share.get("hadReadingCount")
        finished = share.get("finishReadingCount")
        if year not in rows_by_year and not any((duration, days, read, finished)):
            continue
        year_label = f"[{year}](#{year})" if year in rows_by_year else str(year)
        cells = [year_label, format_duration(duration), format_count(days), format_count(read), format_count(finished)]
        annual_rows.append("| " + " | ".join(cells) + " |")
    if annual_rows:
        lines.extend(["## 年度统计", ""])
        if "annual" in charts:
            lines.extend([f"![历年阅读时长和读完本数]({charts['annual']})", ""])
        lines.extend(["| 年份 | 阅读时长 | 有效阅读天数 | 读过 | 读完 |",
                      "| :--- | ---: | ---: | ---: | ---: |", *annual_rows, "",
                      "年度数据与累计数据分别取自微信读书。点击年份可跳转到对应书单。", ""])
        if "monthly" in charts:
            lines.extend([f"![今年每月阅读时长]({charts['monthly']})", ""])

    if rows_by_year:
        lines.extend(["## 已读完书单", "", "按读完日期倒序排列，日期采用北京时间。", ""])
        for year, rows in rows_by_year.items():
            heading = str(year) if year is not None else "日期待补"
            lines.extend([f"### {heading}", "", "| 书名 | 作者 | 读完日期 |", "| :--- | :--- | ---: |", *rows, ""])
    else:
        lines.extend(["暂无已读完的书。", ""])
    return "\n".join(lines)


def write_text(output: Path, content: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=output.parent, encoding="utf-8", delete=False) as file:
        draft = Path(file.name)
        try:
            file.write(content)
            file.close()
            draft.replace(output)
        finally:
            draft.unlink(missing_ok=True)


def save_report(
    output: Path, books: list[tuple[str, str, int]], overall: dict, annual: dict[int, dict],
    charts: dict[str, str], only_if_changed: bool,
) -> None:
    directory = output.parent / (
        Path("images/weread") if output.resolve() == DEFAULT_OUTPUT else Path(f"{output.stem}-assets")
    )
    filenames = {"annual": "annual-summary.svg", "monthly": "monthly-reading.svg"}
    paths = {name: directory / filenames[name] for name in charts}
    links = {
        name: "./" + quote(path.relative_to(output.parent).as_posix())
        for name, path in paths.items()
    }
    report = render_markdown(books, overall, annual, links)
    if only_if_changed and output.is_file():
        previous = output.read_text(encoding="utf-8")
        date_line = re.compile(r"^更新于 \d{4}-\d{2}-\d{2}$", re.MULTILINE)
        if date_line.sub("", report) == date_line.sub("", previous) and all(
            same_chart_labels(path, charts[name]) for name, path in paths.items()
        ):
            print("阅读统计没有变化。")
            return

    for name, path in paths.items():
        write_text(path, charts[name])
    write_text(output, report)


def same_chart_labels(path: Path, svg: str) -> bool:
    # Matplotlib 在 SVG 注释中保留刻度、标题和柱形数值。跨平台字体会改变字形路径。
    if not path.is_file():
        return False
    label = re.compile(r"<!-- (.*?) -->")
    labels = label.findall(svg)
    return bool(labels) and labels == label.findall(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Markdown 输出路径")
    parser.add_argument("--no-charts", action="store_true", help="仅输出文字和表格，无需 Matplotlib")
    parser.add_argument("--only-if-changed", action="store_true", help="阅读数据有变化时才更新文件和日期")
    args = parser.parse_args()

    if not args.no_charts:
        try:
            from weread_charts import draw_charts
        except ModuleNotFoundError as error:
            if error.name != "matplotlib":
                raise
            parser.exit(1, "图表需要 Matplotlib。请运行 uv run --script tools/export_weread_finished_books.py\n")

    connection = HTTPSConnection("i.weread.qq.com", timeout=20)
    try:
        key = load_api_key()
        overall = request_gateway(connection, key, "/readdata/detail", mode="overall")
        books = finished_books(connection, key, overall)
        annual = annual_statistics(connection, key, overall, books)
        charts = {} if args.no_charts else draw_charts(annual, datetime.now(READING_TIMEZONE))
        if args.only_if_changed:
            share = overall.get("shareInfo") or {}
            expected = share.get("finishReadingCount")
            album_count = len(share.get("finishReadingAlbumIds") or [])
            if expected != len(books) + album_count or not books or not annual:
                raise RuntimeError("历史书单或统计数据不完整，停止自动更新。")
            if any(not timestamp or title.startswith("书名暂不可用（") for title, _, timestamp in books):
                raise RuntimeError("部分已读完书籍缺少书名或日期，停止自动更新。")
            for stats in [overall, *annual.values()]:
                if stats.get("totalReadTime") is None or stats.get("readDays") is None:
                    raise RuntimeError("阅读统计缺少时长或天数，停止自动更新。")
        save_report(args.output, books, overall, annual, charts, args.only_if_changed)
    except (RuntimeError, ValueError, OSError) as error:
        parser.exit(1, f"导出失败：{error}\n")
    finally:
        connection.close()

    missing_dates = sum(not finished_at for _, _, finished_at in books)
    print(f"已导出 {len(books)} 本，{missing_dates} 本未返回日期。{args.output}")


if __name__ == "__main__":
    main()
