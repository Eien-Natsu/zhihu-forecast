from collections.abc import Iterable
from datetime import date
from html import escape
from pathlib import Path
from shutil import copyfile
from string import Template

from .domain import Analysis
from .report import DAY, Report, ReportItem, for_period, report_items

ASSETS = Path(__file__).with_name("report_assets")
WEEKDAYS = "一二三四五六日"


def format_day(value: date) -> str:
    return f"{value.month}月{value.day}日"


def card(item: ReportItem, *, to_check: bool) -> str:
    prediction = item.prediction
    fields = [
        ("前提", prediction.condition),
        ("核验条件", prediction.resolution_criterion),
    ]
    if to_check and prediction.resolution_criterion is None:
        fields[1] = ("核验条件", "需人工确认")
    details = "".join(
        f"<div><dt>{label}</dt><dd>{escape(value)}</dd></div>"
        for label, value in fields
        if value
    )
    deadline = (
        f'<time datetime="{item.due.isoformat()}">{item.due.year}年{format_day(item.due)}</time>'
        if item.due
        else escape(prediction.target_time or "未给出")
    )
    if not item.due and prediction.target_time:
        deadline += "（日期待确认）"
    return f"""
    <li class="entry">
      <article>
        <h3>{escape(prediction.claim)}</h3>
        <dl><div><dt>预定核验</dt><dd>{deadline}</dd></div>{details}</dl>
        <footer>
          <span>发现于 <time datetime="{item.discovered.isoformat()}">{format_day(item.discovered)}</time></span>
          <a href="{escape(item.source_url)}" target="_blank" rel="noopener noreferrer">查看原帖 <span aria-hidden="true">↗</span></a>
        </footer>
      </article>
    </li>"""


def section(title: str, ident: str, items: list[ReportItem], empty: str) -> str:
    if items:
        entries = "".join(card(item, to_check=ident == "due") for item in items)
        content = f'<ul class="entries">{entries}</ul>'
    else:
        content = f'<p class="empty">{empty}</p>'
    return f"""
    <section class="panel" aria-labelledby="{ident}">
      <header class="panel-title">
        <h2 id="{ident}">{title}</h2><span class="count">{len(items)} 条</span>
      </header>
      {content}
    </section>"""


def render(
    template: Template, report: Report, report_date: date, *, weekly: bool, notice: str
) -> str:
    name = "周报" if weekly else "日报"
    if weekly:
        period = (
            f"{report.start.year}年{format_day(report.start)}–{format_day(report.end)}"
        )
        if report.start.year != report.end.year:
            period = f"{report.start.year}年{format_day(report.start)}–{report.end.year}年{format_day(report.end)}"
        prefix = "本周"
    else:
        period = f"{report.start.year}年{format_day(report.start)} · 星期{WEEKDAYS[report.start.weekday()]}"
        prefix = "本日"
    return template.substitute(
        name=name,
        period=period,
        date=report_date.isoformat(),
        notice=f'<p class="notice">{escape(notice)}</p>' if notice else "",
        day_current=' aria-current="page"' if not weekly else "",
        week_current=' aria-current="page"' if weekly else "",
        new=section("新增预测", "new", report.new, f"{prefix}暂未发现新预测。"),
        due=section(
            "待检验预测", "due", report.to_check, f"{prefix}没有可排期的待检验预测。"
        ),
    )


def write_site(
    records: Iterable[Analysis], report_date: date, output: Path, *, notice: str = ""
) -> None:
    entries = report_items(records, report_date)
    monday = report_date - DAY * report_date.weekday()
    template = Template((ASSETS / "index.html").read_text(encoding="utf-8"))
    daily = render(
        template,
        for_period(entries, report_date, report_date),
        report_date,
        weekly=False,
        notice=notice,
    )
    weekly = render(
        template,
        for_period(entries, monday, monday + DAY * 6),
        report_date,
        weekly=True,
        notice=notice,
    )
    output.mkdir(parents=True, exist_ok=True)
    (output / "index.html").write_text(daily, encoding="utf-8")
    (output / "weekly.html").write_text(weekly, encoding="utf-8")
    copyfile(ASSETS / "report.css", output / "report.css")
