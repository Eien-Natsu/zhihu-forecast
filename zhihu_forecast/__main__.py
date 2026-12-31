import argparse
import os
import sqlite3
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import nullcontext
from datetime import UTC, date, datetime
from itertools import chain
from pathlib import Path

from pydantic import ValidationError

from .deepseek import MODEL, DeepSeek
from .domain import Analysis, AppError, Extraction, Post
from .report import REPORT_TZ, accepted_due
from .report_site import write_site
from .store import Store
from .zhihu import Zhihu, question_url


def credential(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise AppError(f"缺少环境变量 {name}")
    return value


def warn(message: str) -> None:
    print(message, file=sys.stderr)


def read_posts(path: str) -> Iterator[Post]:
    with (
        nullcontext(sys.stdin) if path == "-" else Path(path).open(encoding="utf-8")
    ) as source:
        for line_no, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                yield Post.model_validate_json(line)
            except ValidationError as exc:
                raise AppError(f"{path} 第 {line_no} 行格式错误\n{exc}") from exc


def analyze(posts: Iterable[Post], store: Store, deepseek: DeepSeek) -> None:
    saved = skipped = 0
    for post in posts:
        if store.contains(post):
            skipped += 1
            continue
        observed_at = datetime.now(UTC)
        try:
            extraction = deepseek.extract(post)
        except AppError as exc:
            raise AppError(f"{post.key} 抽取失败\n{exc}") from exc
        kept = [
            item
            for item in extraction.predictions
            if accepted_due(item, post, observed_at) is not None
        ]
        if len(kept) != len(extraction.predictions):
            extraction = Extraction(
                status="prediction" if kept else "no_prediction",
                predictions=kept,
            )
        analysis = Analysis(
            post=post, observed_at=observed_at, model=MODEL, extraction=extraction
        )
        if store.save(analysis):
            print(analysis.model_dump_json(), flush=True)
            saved += 1
        else:
            skipped += 1
    warn(f"新增快照 {saved} 条，跳过重复快照 {skipped} 条")


def nonnegative(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("需要非负整数")
    return parsed


def nonblank(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("查询词不能为空")
    return value.strip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="zhihu_forecast", description="发现并提取知乎内容中的预测"
    )
    parser.add_argument("--db", default="forecasts.sqlite3", help="SQLite 文件路径")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="从 JSONL 文件或标准输入提取预测")
    ingest.add_argument("input", help="JSONL 路径，用 - 读取标准输入")

    scan = commands.add_parser("scan", help="从知乎开放平台采集和分析")
    scan.add_argument(
        "--query", action="append", type=nonblank, default=[], help="可重复指定搜索词"
    )
    scan.add_argument(
        "--since", type=nonnegative, help="起始 Unix 秒，默认距结束时间六小时"
    )
    scan.add_argument("--until", type=nonnegative, help="结束 Unix 秒，默认当前时间")
    scan.add_argument(
        "--time-field", choices=["CreateTime", "EditTime"], default="CreateTime"
    )
    scan.add_argument(
        "--extra-searches",
        type=nonnegative,
        default=10,
        help="本次拆分窗口的额外请求预算",
    )
    scan.add_argument(
        "--question",
        action="append",
        type=question_url,
        default=[],
        help="可重复指定问题链接",
    )
    scan.add_argument(
        "--answer-pages", type=nonnegative, default=1, help="每个问题最多查询的页数"
    )

    export = commands.add_parser("export", help="按入库顺序导出 JSONL")
    export.add_argument(
        "--status", choices=["prediction", "no_prediction", "insufficient_evidence"]
    )

    report = commands.add_parser("report", help="从 SQLite 生成静态预测日报和周报")
    report.add_argument(
        "--date", type=date.fromisoformat, help="报告日期，默认北京时间今天"
    )
    report.add_argument(
        "--output", type=Path, default=Path("site"), help="静态站点目录"
    )

    report.add_argument("--empty", action="store_true", help="为尚无采集记录的站点生成空报告")

    args = parser.parse_args()
    if args.command == "scan":
        if not (args.query or args.question):
            parser.error("scan 至少需要一个 --query 或 --question")
        if args.question and args.answer_pages == 0:
            parser.error("指定问题时 --answer-pages 必须大于 0")
        args.until = int(time.time()) if args.until is None else args.until
        args.since = max(0, args.until - 6 * 3600) if args.since is None else args.since
        if args.since > args.until:
            parser.error("--since 不能晚于 --until")
    return args


def main() -> int:
    args = parse_args()
    try:
        if args.command == "export":
            if not Path(args.db).is_file():
                raise AppError(f"找不到 SQLite 文件 {args.db}")
            with Store(args.db, read_only=True) as store:
                for record in store.records(args.status):
                    print(record)
            return 0

        if args.command == "report":
            report_date = args.date or datetime.now(REPORT_TZ).date()
            if args.empty:
                write_site([], report_date, args.output, notice="尚未接入自动采集。")
            else:
                with Store(args.db, read_only=True) as store:
                    records = map(Analysis.model_validate_json, store.records("prediction"))
                    write_site(records, report_date, args.output)
            print(
                f"已生成 {args.output / 'index.html'} 和 {args.output / 'weekly.html'}"
            )
            return 0

        api_key = credential("DEEPSEEK_API_KEY")
        if args.command == "ingest":
            with Store(args.db) as store, DeepSeek(api_key) as deepseek:
                analyze(read_posts(args.input), store, deepseek)
        else:
            access_secret = credential("ZHIHU_ACCESS_SECRET")
            with (
                Store(args.db) as store,
                DeepSeek(api_key) as deepseek,
                Zhihu(access_secret) as zhihu,
            ):
                posts = zhihu.scan(
                    list(dict.fromkeys(args.query)),
                    args.time_field,
                    args.since,
                    args.until,
                    args.extra_searches,
                    warn,
                )
                questions = dict.fromkeys(args.question)
                answers = chain.from_iterable(
                    zhihu.answers(url, args.answer_pages, warn) for url in questions
                )
                analyze(chain(posts, answers), store, deepseek)
    except (AppError, OSError, sqlite3.Error, ValidationError) as exc:
        warn(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
