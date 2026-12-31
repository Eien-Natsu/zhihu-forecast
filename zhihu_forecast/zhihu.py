import re
import time
from collections import deque
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from html import unescape
from typing import Annotated, Literal, TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError

from .domain import AppError, Post

SEARCH_LIMIT = 10
BASE_URL = "https://developer.zhihu.com"
Timestamp = Annotated[int, Field(ge=0)]


class RemoteModel(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)


class Envelope(RemoteModel):
    Code: int
    Message: str
    Data: dict | None


class SearchItem(RemoteModel):
    Url: HttpUrl
    Title: str
    ContentText: str
    AuthorName: str
    CreateTime: Timestamp | None = None
    EditTime: Timestamp | None = None


class SearchResults(RemoteModel):
    Items: list[SearchItem]


class AnswerItem(RemoteModel):
    Url: HttpUrl
    Summary: str


class Paging(RemoteModel):
    IsEnd: bool
    NextOffset: Timestamp | None = None


class Answers(RemoteModel):
    Items: list[AnswerItem]
    Paging: Paging


def plain_text(text: str) -> str:
    return unescape(re.sub(r"</?em>", "", text, flags=re.IGNORECASE))


def utc_datetime(timestamp: int | None) -> datetime | None:
    if timestamp is not None:
        return datetime.fromtimestamp(timestamp, UTC)
    return None


def question_url(value: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or url.netloc not in {"www.zhihu.com", "zhihu.com"}
        or not re.fullmatch(r"/question/\d+/?", url.path)
    ):
        raise ValueError("请输入 https://www.zhihu.com/question/… 格式的问题链接")
    return f"https://www.zhihu.com{url.path.rstrip('/')}"


Response = TypeVar("Response", bound=RemoteModel)


class Zhihu:
    def __init__(self, access_secret: str):
        self.client = httpx.Client(
            base_url=BASE_URL,
            headers={
                "Authorization": f"Bearer {access_secret}",
                "Content-Type": "application/json",
            },
            timeout=20,
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.client.close()

    def _get(
        self, endpoint: str, params: dict[str, str | int], response_type: type[Response]
    ) -> Response:
        try:
            response = self.client.get(
                f"/api/v1/content/{endpoint}",
                params=params,
                headers={"X-Request-Timestamp": str(int(time.time()))},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise AppError(
                f"知乎 {endpoint} 请求失败，HTTP {exc.response.status_code}"
            ) from exc
        except httpx.RequestError as exc:
            raise AppError(f"知乎 {endpoint} 连接失败，{type(exc).__name__}") from exc
        try:
            envelope = Envelope.model_validate_json(response.content)
            if envelope.Code != 0:
                raise AppError(
                    f"知乎 {endpoint} 返回错误 {envelope.Code}，{envelope.Message}"
                )
            return response_type.model_validate(envelope.Data)
        except ValidationError as exc:
            raise AppError(f"知乎 {endpoint} 响应格式不符\n{exc}") from exc

    def search(self, query: str, field: str, since: int, until: int) -> list[Post]:
        result = self._get(
            "zhihu_search",
            {
                "Query": query,
                "Count": SEARCH_LIMIT,
                "SortBy": f"{field}:desc:({since},{until})",
            },
            SearchResults,
        )
        return [
            Post(
                url=item.Url,
                title=plain_text(item.Title),
                text=plain_text(item.ContentText),
                author=item.AuthorName,
                created_at=utc_datetime(item.CreateTime),
                edited_at=utc_datetime(item.EditTime),
                evidence_scope="summary",
            )
            for item in result.Items
        ]

    def answers(
        self, question: str, max_pages: int, warn: Callable[[str], None]
    ) -> Iterator[Post]:
        offset = 0
        for _ in range(max_pages):
            result = self._get(
                "question_answers",
                {"QuestionUrl": question, "Offset": offset, "Limit": 50},
                Answers,
            )
            for item in result.Items:
                yield Post(
                    url=item.Url,
                    text=plain_text(item.Summary),
                    evidence_scope="summary",
                )
            if result.Paging.IsEnd:
                return
            next_offset = result.Paging.NextOffset
            if next_offset is None or next_offset <= offset:
                raise AppError(f"{question} 回答分页缺少有效 NextOffset，已停止翻页")
            offset = next_offset
        warn(f"{question} 达到回答分页预算，剩余回答待补查")

    def scan(
        self,
        queries: list[str],
        field: Literal["CreateTime", "EditTime"],
        since: int,
        until: int,
        extra_requests: int,
        warn: Callable[[str], None],
    ) -> Iterator[Post]:
        windows = deque((query, since, until) for query in queries)
        while windows:
            query, start, end = windows.popleft()
            posts = self.search(query, field, start, end)
            yield from posts
            if len(posts) < SEARCH_LIMIT:
                continue
            if start < end and extra_requests >= 2:
                midpoint = (start + end) // 2
                windows.extend(((query, start, midpoint), (query, midpoint + 1, end)))
                extra_requests -= 2
            else:
                warn(f"搜索已达上限，可能漏报 [{start}, {end}] {field} {query}")
