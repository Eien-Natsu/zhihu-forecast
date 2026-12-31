import re
from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from unicodedata import normalize
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .domain import Analysis, Prediction

REPORT_TZ = ZoneInfo("Asia/Shanghai")
DAY = timedelta(days=1)

# Only interpret expressions with a definite day or final day of a period.
CALENDAR_TARGET = re.compile(
    r"(?P<year>\d{4})(?:年(?:(?P<month>\d{1,2})月(?:(?P<day>\d{1,2})[日号]|底)?|底)?"
    r"|-(?P<iso_month>\d{2})(?:-(?P<iso_day>\d{2}))?)?"
)
RELATIVE_YEAR = {"今年": 0, "明年": 1, "后年": 2}
UNSUPPORTED_SUFFIX = (
    "左右",
    "以后",
    "之后",
    "前后",
    "以来",
    "或",
    "上半年",
    "下半年",
    "上旬",
    "中旬",
    "下旬",
    "季度",
    "Q",
    "第",
    "春节",
    "年初",
    "年中",
)
YEAR_PERIOD = re.compile(
    r"(\d{4})年?(上半年|下半年|Q[1-4]|第?[一二三四1234]季度)", re.IGNORECASE
)
RANGE_CONTINUATION = re.compile(r"[到至–—~～-](?=[\d一二三四五六七八九十明后今本下])")


def compact(value: str | None) -> str:
    return "".join(normalize("NFKC", value or "").split())


def deadline(prediction: Prediction, anchor: datetime | None) -> date | None:
    target = compact(prediction.target_time)
    if not target:
        return None
    evidence = compact("\n".join(prediction.evidence))
    before, found, after = evidence.partition(target)
    if (
        not found
        or before[-1:].isdigit()
        or after[:1].isdigit()
        or after.startswith(UNSUPPORTED_SUFFIX)
        or RANGE_CONTINUATION.match(after)
    ):
        return None

    target = re.sub(r"^(?:截至|不晚于|最迟)", "", target)
    explicit_before = after.startswith(("前", "之前")) or target.endswith("前")
    target = target.removesuffix("之前").removesuffix("前")
    if target == "年底" and anchor is not None:
        target = f"{anchor.astimezone(REPORT_TZ).year}年底"
    for expression, offset in RELATIVE_YEAR.items():
        if target.startswith(expression):
            if anchor is None:
                return None
            year = anchor.astimezone(REPORT_TZ).year + offset
            suffix = target[len(expression) :].removeprefix("年")
            target = f"{year}年{suffix}"
            break
    year_period = YEAR_PERIOD.fullmatch(target)
    if year_period and not explicit_before:
        year = int(year_period[1])
        period = year_period[2]
        if year == 0:
            return None
        if period in {"上半年", "下半年"}:
            month = 6 if period == "上半年" else 12
        else:
            quarter = (
                period[1]
                if period.upper().startswith("Q")
                else period.removeprefix("第")[0]
            )
            month = 3 * (
                ("一二三四".index(quarter) + 1)
                if quarter in "一二三四"
                else int(quarter)
            )
        return date(year, month, monthrange(year, month)[1])
    if target in {"今天", "明天", "后天", "本周", "下周", "本月", "下月"}:
        if anchor is None or explicit_before:
            return None
        start = anchor.astimezone(REPORT_TZ).date()
        if target.endswith("天"):
            return start + DAY * ("今天", "明天", "后天").index(target)
        if target.endswith("周"):
            return start + DAY * (6 - start.weekday() + 7 * (target == "下周"))
        year, month = start.year, start.month
        if target == "下月":
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return date(year, month, monthrange(year, month)[1])

    match = CALENDAR_TARGET.fullmatch(target)
    if not match:
        return None
    if explicit_before and not (
        target.endswith("底") or match["day"] or match["iso_day"]
    ):
        return None
    year = int(match["year"])
    month = int(match["month"] or match["iso_month"] or 12)
    try:
        day = int(match["day"] or match["iso_day"] or monthrange(year, month)[1])
        return date(year, month, day)
    except ValueError:
        return None


def source_date(post, observed_at) -> date:
    anchor = post.published_at or post.created_at or observed_at
    return anchor.astimezone(REPORT_TZ).date()


def one_year_later(day: date) -> date:
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return date(day.year + 1, 2, 28)


def prediction_due(prediction: Prediction, post) -> date | None:
    return deadline(prediction, post.published_at or post.created_at)


def accepted_due(prediction: Prediction, post, observed_at: datetime) -> date | None:
    if prediction.resolution_criterion is None or not prediction.verifiable:
        return None
    due = prediction_due(prediction, post)
    if due is None or due > one_year_later(source_date(post, observed_at)):
        return None
    return due


@dataclass(frozen=True)
class ReportItem:
    prediction: Prediction
    source_key: str
    source_url: str
    discovered: date
    due: date


@dataclass(frozen=True)
class ReportGroup:
    source_key: str
    source_url: str
    predictions: tuple[ReportItem, ...]


@dataclass(frozen=True)
class Report:
    start: date
    end: date
    new: list[ReportGroup]
    to_check: list[ReportGroup]


def report_items(records: Iterable[Analysis], report_date: date) -> list[ReportItem]:
    items: dict[tuple[str, str, str, str], ReportItem] = {}
    for record in sorted(records, key=lambda entry: entry.observed_at):
        discovered = record.observed_at.astimezone(REPORT_TZ).date()
        if discovered > report_date:
            break
        post = record.post
        url = urlsplit(str(post.url))
        source_url = f"{url.scheme}://{url.netloc.rsplit('@', 1)[-1]}{url.path}"
        for prediction in record.extraction.predictions:
            due = accepted_due(prediction, post, record.observed_at)
            if due is None:
                continue
            key = (
                post.key,
                compact(prediction.claim).rstrip("。！？.!?"),
                compact(prediction.target_time),
                compact(prediction.condition),
            )
            if key not in items:
                items[key] = ReportItem(
                    prediction, post.key, source_url, discovered, due
                )
    return list(items.values())


def group_by_source(items: Iterable[ReportItem]) -> list[ReportGroup]:
    groups: dict[str, list[ReportItem]] = {}
    for item in items:
        groups.setdefault(item.source_key, []).append(item)
    return [
        ReportGroup(key, entries[0].source_url, tuple(entries))
        for key, entries in groups.items()
    ]


def for_period(items: list[ReportItem], start: date, end: date) -> Report:
    new = sorted(
        (item for item in items if start <= item.discovered <= end),
        key=lambda item: item.discovered,
        reverse=True,
    )
    to_check = sorted(
        (item for item in items if start <= item.due <= end),
        key=lambda item: (item.due, item.discovered),
    )
    return Report(start, end, group_by_source(new), group_by_source(to_check))
