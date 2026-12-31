import io
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import HttpUrl

from zhihu_forecast.__main__ import analyze
from zhihu_forecast.domain import Analysis, Extraction, Post, Prediction
from zhihu_forecast.report import deadline, for_period, report_items
from zhihu_forecast.report_site import write_site
from zhihu_forecast.store import Store


def prediction(
    claim, target, evidence=None, criterion="以官方发布为准", verifiable=True
):
    return Prediction(
        claim=claim,
        evidence=evidence or f"我预计{target}正式上线。",
        target_time=target,
        condition=None,
        resolution_criterion=criterion,
        verifiable=verifiable,
    )


def analysis(number, observed, claim, target, published=None):
    item = prediction(claim, target)
    return Analysis(
        post=Post(
            url=HttpUrl(f"https://www.zhihu.com/answer/{number}?tracking=private"),
            text="".join(item.evidence),
            published_at=datetime.fromisoformat(published) if published else None,
            evidence_scope="summary",
        ),
        observed_at=datetime.fromisoformat(observed),
        model="fixture",
        extraction=Extraction(status="prediction", predictions=[item]),
    )


def claims(groups):
    return [item.prediction.claim for group in groups for item in group.predictions]


class ReportTest(unittest.TestCase):
    def test_deadline_uses_source_date_and_keeps_ambiguous_targets_unscheduled(self):
        anchor = datetime.fromisoformat("2026-12-31T16:05:00+00:00")
        cases = [
            ("2026-12-31", None, date(2026, 12, 31)),
            ("明年3月", anchor, date(2028, 3, 31)),
            ("明年一季度", anchor, date(2028, 3, 31)),
            ("2027年1月2日前", None, date(2027, 1, 2)),
            ("2027年底前", None, date(2027, 12, 31)),
            ("2027年前", None, None),
            ("2027年上半年", None, date(2027, 6, 30)),
            ("下周", anchor, date(2027, 1, 10)),
            ("明年", None, None),
            ("2027年2月30日", None, None),
            ("最近几年", anchor, None),
        ]
        for target, published, expected in cases:
            with self.subTest(target=target):
                self.assertEqual(
                    deadline(prediction("正式上线", target), published), expected
                )

        item = prediction("正式上线", "2027年", "我预计2027年左右正式上线。")
        self.assertIsNone(deadline(item, anchor))
        item = prediction("正式上线", "2027年", "我预计2027年下半年正式上线。")
        self.assertIsNone(deadline(item, anchor))
        item = prediction("正式上线", "2027年", "不知何时会正式上线。")
        self.assertIsNone(deadline(item, anchor))

    def test_reports_use_first_discovery_beijing_time_and_whole_week_deadlines(self):
        day = date(2026, 12, 31)
        old = analysis(1, "2026-12-13T00:00:00+00:00", "今天到期的旧预测", "2026-12-31")
        recent = analysis(2, "2026-12-30T16:00:00+00:00", "跨午夜发现", "2027-01-02")
        duplicate = analysis(
            1, "2026-12-31T00:00:00+00:00", "今天到期的旧预测", "2026-12-31"
        )
        future = analysis(3, "2026-12-31T16:00:00+00:00", "明日才发现", "2027-01-02")
        items = report_items([recent, duplicate, future, old], day)
        daily = for_period(items, day, day)
        weekly = for_period(items, date(2026, 12, 28), date(2027, 1, 3))
        self.assertEqual(claims(daily.new), ["跨午夜发现"])
        self.assertEqual(claims(daily.to_check), ["今天到期的旧预测"])
        self.assertEqual(
            claims(weekly.to_check),
            ["今天到期的旧预测", "跨午夜发现"],
        )

    def test_static_site_has_navigation_and_only_public_fields(self):
        entry = analysis(1, "2026-12-31T00:00:00+00:00", "<测试标题>", "2026-12-31")
        with TemporaryDirectory() as directory:
            output = Path(directory)
            write_site([entry], date(2026, 12, 31), output)
            daily = (output / "index.html").read_text()
            weekly = (output / "weekly.html").read_text()
            self.assertIn('href="./index.html" aria-current="page"', daily)
            self.assertIn('href="./weekly.html" aria-current="page"', weekly)
            self.assertIn("2026年12月28日–2027年1月3日", weekly)
            self.assertIn("&lt;测试标题&gt;", daily)
            self.assertIn("https://www.zhihu.com/answer/1", daily)
            self.assertIn("我预计2026-12-31正式上线。", daily)
            self.assertNotIn("tracking=private", daily)
            self.assertTrue((output / "report.css").is_file())
            self.assertTrue((output / "report.js").is_file())

    def test_only_verifiable_near_term_dated_predictions_are_kept(self):
        observed = "2026-12-31T00:00:00+00:00"
        cases = [
            ("有明确日期", "2027年6月1日", "以官方发布为准", None, True),
            ("超过一年", "2028年1月2日", "以官方发布为准", None, False),
            ("没有核验条件", "2027年6月1日", None, None, False),
            ("没有明确日期", "未来几年", "以官方发布为准", None, False),
            (
                "按发帖时间算超过一年",
                "2026年6月1日",
                "以官方发布为准",
                "2025-01-01T00:00:00+00:00",
                False,
            ),
        ]
        records = []
        for number, (claim, target, criterion, published, _) in enumerate(cases):
            item = prediction(claim, target, criterion=criterion)
            records.append(
                Analysis(
                    post=Post(
                        url=HttpUrl(f"https://www.zhihu.com/answer/{number}"),
                        text="".join(item.evidence),
                        published_at=(
                            datetime.fromisoformat(published) if published else None
                        ),
                        evidence_scope="summary",
                    ),
                    observed_at=datetime.fromisoformat(observed),
                    model="fixture",
                    extraction=Extraction(status="prediction", predictions=[item]),
                )
            )
        items = report_items(records, date(2026, 12, 31))
        self.assertEqual(
            [item.prediction.claim for item in items], ["有明确日期"]
        )

    def test_site_paginates_entries_in_pages_of_ten(self):
        records = [
            analysis(
                number,
                "2026-12-31T00:00:00+00:00",
                f"预测 {number}",
                "2026-12-31",
            )
            for number in range(23)
        ]
        with TemporaryDirectory() as directory:
            output = Path(directory)
            write_site(records, date(2026, 12, 31), output)
            daily = (output / "index.html").read_text()
        self.assertEqual(daily.count('<li class="entry">'), 20)
        self.assertEqual(daily.count('<li class="entry" hidden>'), 26)
        self.assertEqual(daily.count('class="pager"'), 2)
        self.assertEqual(daily.count("第 <span data-current>1</span> / 3 页"), 2)

    def test_same_post_predictions_share_one_entry(self):
        first = prediction(
            "预测一",
            "2027年6月1日",
            ["我预计2027年6月1日上线。", "届时会同步发布新版。"],
        )
        second = prediction("预测二", "2027年7月1日")
        post = Post(
            url=HttpUrl("https://www.zhihu.com/answer/9"),
            text="我预计2027年6月1日上线。届时会同步发布新版。我预计2027年7月1日正式上线。",
            evidence_scope="full_text",
        )
        record = Analysis(
            post=post,
            observed_at=datetime.fromisoformat("2026-12-31T00:00:00+00:00"),
            model="fixture",
            extraction=Extraction(
                status="prediction", predictions=[first, second]
            ),
        )
        items = report_items([record], date(2026, 12, 31))
        daily = for_period(items, date(2026, 12, 31), date(2026, 12, 31))
        self.assertEqual(len(items), 2)
        self.assertEqual(len(daily.new), 1)
        self.assertEqual(claims(daily.new), ["预测一", "预测二"])
        with TemporaryDirectory() as directory:
            output = Path(directory)
            write_site([record], date(2026, 12, 31), output)
            html = (output / "index.html").read_text()
        self.assertEqual(html.count('class="source-link"'), 1)
        self.assertIn("预测一", html)
        self.assertIn("预测二", html)
        self.assertIn("届时会同步发布新版。", html)

    def test_predictions_marked_unverifiable_are_excluded(self):
        item = Prediction(
            claim="技术迭代对行业的影响明年会开始显现。",
            evidence=["技术迭代对行业的影响明年会开始显现。"],
            target_time="明年",
            condition=None,
            resolution_criterion="到明年，技术迭代对行业的影响是否开始显现。",
            verifiable=False,
        )
        record = Analysis(
            post=Post(
                url=HttpUrl("https://www.zhihu.com/answer/10"),
                text="技术迭代对行业的影响明年会开始显现。",
                published_at=datetime.fromisoformat("2026-12-31T00:00:00+00:00"),
                evidence_scope="summary",
            ),
            observed_at=datetime.fromisoformat("2026-12-31T00:00:00+00:00"),
            model="fixture",
            extraction=Extraction(status="prediction", predictions=[item]),
        )
        self.assertEqual(report_items([record], date(2026, 12, 31)), [])
        legacy = Prediction.model_validate_json(
            '{"claim":"旧记录","evidence":["旧记录"],"target_time":"明年",'
            '"condition":null,"resolution_criterion":"以官方发布为准"}'
        )
        self.assertFalse(legacy.verifiable)

    def test_analysis_drops_unqualified_predictions_before_storing(self):
        class FakeDeepSeek:
            def extract(self, post):
                return Extraction(
                    status="prediction",
                    predictions=[
                        prediction("保留", "2027年6月1日"),
                        prediction("过远期", "2028年1月2日"),
                        prediction("无截止日期", "未来几年"),
                    ],
                )

        post = Post(
            url=HttpUrl("https://www.zhihu.com/answer/1"),
            text="我预计2027年6月1日、2028年1月2日和未来几年正式上线。",
            evidence_scope="summary",
        )
        with (
            Store(":memory:") as store,
            patch("zhihu_forecast.__main__.datetime") as clock,
            redirect_stdout(io.StringIO()),
        ):
            clock.now.return_value = datetime.fromisoformat("2026-12-31T00:00:00+00:00")
            analyze([post], store, FakeDeepSeek())
            saved = list(store.records(None))
        self.assertEqual(len(saved), 1)
        record = Analysis.model_validate_json(saved[0])
        self.assertEqual(
            [item.claim for item in record.extraction.predictions], ["保留"]
        )
