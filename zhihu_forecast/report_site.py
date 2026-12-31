from collections.abc import Iterable
from datetime import date
from html import escape
from pathlib import Path
from shutil import copyfile
from string import Template

from .domain import Analysis
from .report import DAY, Report, ReportGroup, ReportItem, for_period, report_items

ASSETS = Path(__file__).with_name("report_assets")
WEEKDAYS = "一二三四五六日"
PAGE_SIZE = 10


def format_day(value: date) -> str:
    return f"{value.month}月{value.day}日"


def prediction_card(item: ReportItem) -> str:
    prediction = item.prediction
    fields = [
        ("前提", prediction.condition),
        ("核验条件", prediction.resolution_criterion),
    ]
    details = "".join(
        f"<div><dt>{label}</dt><dd>{escape(value)}</dd></div>"
        for label, value in fields
        if value
    )
    quotes = "".join(
        f"<blockquote>{escape(quote)}</blockquote>" for quote in prediction.evidence
    )
    deadline = f'<time datetime="{item.due.isoformat()}">{item.due.year}年{format_day(item.due)}</time>'
    return f"""
        <li class="prediction">
          <h3>{escape(prediction.claim)}</h3>
          {quotes}
          <dl><div><dt>预定核验</dt><dd>{deadline}</dd></div>{details}</dl>
          <p class="discovered">发现于 <time datetime="{item.discovered.isoformat()}">{format_day(item.discovered)}</time></p>
        </li>"""


def card(group: ReportGroup, *, hidden: bool) -> str:
    predictions = "".join(prediction_card(item) for item in group.predictions)
    hidden_attr = " hidden" if hidden else ""
    return f"""
    <li class="entry"{hidden_attr}>
      <article>
        <h3 class="source-link"><a href="{escape(group.source_url)}" target="_blank" rel="noopener noreferrer">查看原帖 <span aria-hidden="true">↗</span></a></h3>
        <ul class="predictions">{predictions}</ul>
      </article>
    </li>"""


def section(title: str, ident: str, groups: list[ReportGroup], empty: str) -> str:
    if groups:
        entries = "".join(
            card(group, hidden=index >= PAGE_SIZE)
            for index, group in enumerate(groups)
        )
        content = f'<ul class="entries">{entries}</ul>'
        pages = (len(groups) + PAGE_SIZE - 1) // PAGE_SIZE
        if pages > 1:
            content += f"""
      <nav class="pager" aria-label="{title}分页">
        <button type="button" data-action="prev" disabled>上一页</button>
        <span class="pager-status" aria-live="polite">第 <span data-current>1</span> / {pages} 页</span>
        <button type="button" data-action="next">下一页</button>
      </nav>"""
        count = (
            f"{len(groups)} 帖 · "
            f"{sum(len(group.predictions) for group in groups)} 条预测"
        )
    else:
        content = f'<p class="empty">{empty}</p>'
        count = "0 条"
    return f"""
    <section class="panel" aria-labelledby="{ident}">
      <header class="panel-title">
        <h2 id="{ident}">{title}</h2><span class="count">{count}</span>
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
    copyfile(ASSETS / "report.js", output / "report.js")
