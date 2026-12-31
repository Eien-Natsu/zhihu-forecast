import re
from hashlib import sha256
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
    model_validator,
)

NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
Status = Literal["prediction", "no_prediction", "insufficient_evidence"]


class AppError(Exception):
    pass


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Post(Contract):
    url: HttpUrl
    text: str
    title: str = ""
    author: str | None = None
    created_at: AwareDatetime | None = None
    published_at: AwareDatetime | None = None
    edited_at: AwareDatetime | None = None
    evidence_scope: Literal["summary", "full_text"]

    @property
    def key(self) -> str:
        url = urlsplit(str(self.url))
        if url.hostname in {"www.zhihu.com", "zhihu.com"}:
            answer = re.fullmatch(r"/(?:question/\d+/)?answer/(\d+)/?", url.path)
            if answer:
                return f"zhihu:answer:{answer[1]}"
            return f"https://www.zhihu.com{url.path.rstrip('/')}"
        if url.hostname == "zhuanlan.zhihu.com":
            return f"https://zhuanlan.zhihu.com{url.path.rstrip('/')}"
        return url._replace(fragment="").geturl()

    @property
    def revision(self) -> str:
        snapshot = self.model_dump_json(exclude={"url"})
        return sha256(snapshot.encode("utf-8")).hexdigest()


class Prediction(Contract):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)

    claim: NonBlank
    evidence: list[NonBlank] = Field(min_length=1)
    target_time: NonBlank | None
    condition: NonBlank | None
    resolution_criterion: NonBlank | None
    verifiable: bool

    @field_validator("evidence", mode="before")
    @classmethod
    def accept_legacy_evidence(cls, value):
        if isinstance(value, str):
            return [value]
        return value

    @model_validator(mode="before")
    @classmethod
    def reject_legacy_verifiable(cls, data):
        if isinstance(data, dict) and "verifiable" not in data:
            return {**data, "verifiable": False}
        return data


class Extraction(Contract):
    status: Status
    predictions: list[Prediction]

    @model_validator(mode="after")
    def check_status(self) -> Self:
        if (self.status == "prediction") != bool(self.predictions):
            raise ValueError("只有 prediction 状态可以且必须包含预测")
        return self

    def check_evidence(self, post: Post) -> None:
        for item in self.predictions:
            for quote in item.evidence:
                if quote not in post.title and quote not in post.text:
                    raise AppError("DeepSeek 返回的证据并非标题或文本中的连续原句")


class Analysis(Contract):
    post: Post
    observed_at: AwareDatetime
    model: str
    extraction: Extraction
