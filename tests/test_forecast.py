import json
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
from pydantic import HttpUrl, ValidationError

from zhihu_forecast.domain import Analysis, AppError, Extraction, Post
from zhihu_forecast.store import Store
from zhihu_forecast.zhihu import Zhihu


def post(text: str = "明年会量产。") -> Post:
    return Post.model_validate_json(
        json.dumps(
            {
                "url": "https://www.zhihu.com/answer/123",
                "text": text,
                "evidence_scope": "summary",
            }
        )
    )


class ForecastTest(unittest.TestCase):
    def test_exact_evidence_and_status(self):
        extraction = Extraction.model_validate_json(
            '{"status":"prediction","predictions":[{"claim":"明年量产","evidence":"明年会量产。",'
            '"target_time":"明年","condition":null,"resolution_criterion":null}]}'
        )
        self.assertEqual(extraction.predictions[0].evidence, ["明年会量产。"])
        extraction.check_evidence(post())
        with self.assertRaisesRegex(AppError, "连续原句"):
            extraction.check_evidence(post("明年有希望量产。"))
        with self.assertRaises(ValidationError):
            Extraction(status="prediction", predictions=[])

    def test_multiple_predictions_and_evidence_quotes_in_one_post(self):
        extraction = Extraction.model_validate_json(
            '{"status":"prediction","predictions":['
            '{"claim":"明年量产","evidence":["明年会量产。","预计二月发布。"],'
            '"target_time":"明年","condition":null,"resolution_criterion":null},'
            '{"claim":"后年降价","evidence":["后年降价两成。"],'
            '"target_time":"后年","condition":null,"resolution_criterion":null}]}'
        )
        text = "明年会量产。预计二月发布。后年降价两成。"
        extraction.check_evidence(post(text))
        self.assertEqual(len(extraction.predictions), 2)
        with self.assertRaisesRegex(AppError, "连续原句"):
            extraction.check_evidence(post("明年会量产。"))

    def test_extra_model_fields_are_ignored(self):
        extraction = Extraction.model_validate_json(
            '{"status":"prediction","predictions":[{"claim":"明年量产",'
            '"evidence":["明年会量产。"],"target_time":"明年","condition":null,'
            '"resolution_criterion":null,"verifiable":true,"verifiable_note":"说明"}]}'
        )
        self.assertTrue(extraction.predictions[0].verifiable)

    def test_deduplication_preserves_changed_versions(self):
        original = post()
        duplicate = original.model_copy(
            update={
                "url": HttpUrl(
                    "https://www.zhihu.com/question/4/answer/123?utm_source=abc"
                )
            }
        )
        updated = post("两年后会量产。")
        stamp = datetime.now(UTC)
        extraction = Extraction(status="no_prediction", predictions=[])

        with Store(":memory:") as store:
            self.assertTrue(
                store.save(
                    Analysis(
                        post=original,
                        observed_at=stamp,
                        model="model",
                        extraction=extraction,
                    )
                )
            )
            self.assertTrue(store.contains(duplicate))
            self.assertFalse(
                store.save(
                    Analysis(
                        post=duplicate,
                        observed_at=stamp,
                        model="model",
                        extraction=extraction,
                    )
                )
            )
            self.assertFalse(store.contains(updated))
            self.assertTrue(
                store.save(
                    Analysis(
                        post=updated,
                        observed_at=stamp,
                        model="model",
                        extraction=extraction,
                    )
                )
            )
            self.assertEqual(2, len(list(store.records("no_prediction"))))

    def test_search_splits_saturated_windows_and_reports_unresolved_windows(self):
        with (
            Zhihu("test") as zhihu,
            patch.object(zhihu, "search", return_value=[post()] * 10) as search,
        ):
            notices = []
            candidates = list(
                zhihu.scan(["未来"], "CreateTime", 10, 13, 2, notices.append)
            )
        self.assertEqual(len(candidates), 30)
        self.assertEqual(
            [call.args[2:] for call in search.call_args_list],
            [(10, 13), (10, 11), (12, 13)],
        )
        self.assertEqual(len(notices), 2)

    def test_zhihu_response_and_empty_answer_page(self):
        offsets = []

        def respond(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test")
            self.assertTrue(request.headers["X-Request-Timestamp"].isdigit())
            if request.url.path.endswith("zhihu_search"):
                self.assertEqual(request.url.params["SortBy"], "CreateTime:desc:(1,2)")
                data = {
                    "Items": [
                        {
                            "Url": "https://www.zhihu.com/answer/123",
                            "Title": "趋势",
                            "ContentText": "<em>明年</em>会量产。",
                            "AuthorName": "作者",
                            "CreateTime": 2,
                        }
                    ]
                }
            else:
                offset = request.url.params["Offset"]
                offsets.append(offset)
                if offset == "0":
                    data = {"Items": [], "Paging": {"IsEnd": False, "NextOffset": 50}}
                else:
                    data = {
                        "Items": [
                            {
                                "Url": "https://www.zhihu.com/answer/123",
                                "Summary": "明年会量产。",
                            }
                        ],
                        "Paging": {"IsEnd": True},
                    }
            return httpx.Response(
                200, json={"Code": 0, "Message": "success", "Data": data}
            )

        with Zhihu("test") as zhihu:
            zhihu.client.close()
            zhihu.client = httpx.Client(
                transport=httpx.MockTransport(respond),
                base_url="https://developer.zhihu.com",
                headers={"Authorization": "Bearer test"},
            )
            hits = zhihu.search("未来", "CreateTime", 1, 2)
            answers = list(
                zhihu.answers("https://www.zhihu.com/question/4", 2, self.fail)
            )
        self.assertEqual(hits[0].text, answers[0].text)
        self.assertEqual(hits[0].key, answers[0].key)
        self.assertEqual(hits[0].created_at, datetime.fromtimestamp(2, UTC))
        self.assertEqual(offsets, ["0", "50"])
