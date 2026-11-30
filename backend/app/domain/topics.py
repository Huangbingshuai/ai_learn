import ipaddress
import unicodedata
from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

SAVED_SOURCE_MAX_AGE = timedelta(days=30)


def normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(
        ch for ch in folded if not ch.isspace() and not unicodedata.category(ch).startswith("P")
    )


def live_topic_key(title: str) -> str:
    return "live-" + sha256(normalize(title).encode()).hexdigest()[:59]


def generation_topic_key(job_id: str) -> str:
    """Give every successful generation its own question-bank entry."""
    return f"run-{UUID(job_id).hex}"


class EvidenceView(BaseModel):
    evidenceId: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=1600)
    sourceTitle: str = Field(min_length=1, max_length=200)
    sourceOrganization: str | None = Field(default=None, max_length=120)
    sourceUrl: str | None = Field(default=None, max_length=2048)
    verifiedAt: date | None = None
    sourceType: Literal["web", "document", "video_subtitle", "video_asr", "webpage"] = "web"
    location: str | None = Field(default=None, max_length=120)
    startTime: float | None = Field(default=None, ge=0)
    endTime: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def valid_video_range(self):
        if self.sourceUrl:
            try:
                url = urlsplit(self.sourceUrl)
                port = url.port
            except ValueError as error:
                raise ValueError("Expected a public source URL") from error
            allowed_schemes = {"http", "https"} if self.sourceType == "webpage" else {"https"}
            if (
                url.scheme not in allowed_schemes
                or not url.hostname
                or url.username
                or url.password
                or port not in (None, 80, 443)
            ):
                raise ValueError("Expected a public source URL")
            host = url.hostname.lower().rstrip(".")
            if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
                raise ValueError("Expected a public source URL")
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None
            if address is not None and not address.is_global:
                raise ValueError("Expected a public source URL")
        if self.sourceType in {"video_subtitle", "video_asr"}:
            if not self.sourceUrl or self.startTime is None or self.endTime is None:
                raise ValueError("Video evidence requires a source URL and time range")
            if self.endTime < self.startTime:
                raise ValueError("Video evidence end time must follow its start time")
        elif self.startTime is not None or self.endTime is not None:
            raise ValueError("Only video evidence can include time ranges")
        if self.sourceType == "webpage" and not self.sourceUrl:
            raise ValueError("Webpage evidence requires a source URL")
        return self


class TopicView(BaseModel):
    topicKey: str
    quizId: str
    title: str
    createdAt: datetime
    originalInput: str | None = None
    art: Literal["topic"] = "topic"
    canDelete: bool = True
    attemptId: str | None = None
    answeredCount: int | None = None
    totalQuestions: int | None = None
    attemptStatus: Literal["ACTIVE", "PASSED", "ABANDONED"] | None = None
