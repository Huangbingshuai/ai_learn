from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class StageModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["qwen", "deepseek"]
    model: str = Field(min_length=1, max_length=128, pattern=r"\S")
    thinking: Literal["disabled"] = "disabled"
    timeout: float = Field(gt=0)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["development", "production"] = "production"
    database_url: str = "postgresql+psycopg://qingzhi:qingzhi-local@127.0.0.1:55432/qingzhi"
    wechat_app_id: str = ""
    wechat_app_secret: SecretStr = SecretStr("")
    wechat_timeout: float = Field(default=8, gt=0)
    login_limit: int = Field(default=60, gt=0)
    ai_provider: Literal["qwen", "deepseek"] = "qwen"
    dashscope_api_key: SecretStr = SecretStr("")
    dashscope_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    alapi_token: SecretStr = SecretStr("")
    video_asr_region: Literal["cn-beijing", "ap-southeast-1"] = "cn-beijing"
    video_asr_workspace: str = ""
    video_audio_oss_endpoint: str = ""
    video_audio_oss_bucket: str = ""
    video_audio_oss_access_key_id: SecretStr = SecretStr("")
    video_audio_oss_access_key_secret: SecretStr = SecretStr("")
    question_illustration_model: str = Field(default="qwen-image-3.0", min_length=1, max_length=128)
    question_illustration_concurrency: int = Field(default=3, ge=1, le=6)
    question_illustration_max_ratio: float = Field(default=0.5, gt=0, le=1)
    question_illustration_requests_per_minute: int = Field(default=10, ge=1, le=20)
    question_illustration_timeout_seconds: int = Field(default=90, ge=10, le=180)
    question_illustration_poll_seconds: float = Field(default=2, ge=0.5, le=10)
    question_illustration_oss_endpoint: str = ""
    question_illustration_oss_bucket: str = ""
    question_illustration_oss_access_key_id: SecretStr = SecretStr("")
    question_illustration_oss_access_key_secret: SecretStr = SecretStr("")
    video_max_duration_minutes: int = Field(default=120, ge=1, le=240)
    video_max_audio_bytes: int = Field(
        default=100 * 1024 * 1024, ge=1_000_000, le=500 * 1024 * 1024
    )
    qwen_model: str = "qwen-flash"
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_model: str = "deepseek-flash"
    tavily_api_key: SecretStr = SecretStr("")
    search_timeout: float = Field(default=15, gt=0, le=40)
    model_timeout: float = Field(default=100, gt=0)
    repair_model_timeout: float = Field(default=180, gt=0)
    quiz_stage_models: dict[
        Literal["planning", "sources", "generation", "review", "repair"], StageModelConfig
    ] = Field(default_factory=dict)
    user_daily_generation_limit: int = Field(default=8, ge=0)
    global_daily_generation_limit: int = Field(default=500, ge=0)
    user_daily_attempt_limit: int = Field(default=200, ge=0)
    user_daily_summary_limit: int = Field(default=24, ge=0)
    global_daily_summary_limit: int = Field(default=1200, ge=0)
    quiz_hours: int = Field(default=24, gt=0)
    job_minutes: int = Field(default=25, gt=0)
    worker_poll_seconds: float = Field(default=1, gt=0)
    max_generation_calls: int = Field(default=8, ge=4)
    max_rag_document_calls: int = Field(default=64, ge=8, le=256)
    max_summary_calls: int = Field(default=4, ge=2)
    max_search_requests_per_job: int = Field(default=4, ge=1, le=4)
    max_search_credits_per_job: int = Field(default=8, ge=1, le=8)
    document_max_upload_bytes: int = Field(default=15 * 1024 * 1024, gt=0, le=50 * 1024 * 1024)
    document_max_extracted_chars: int = Field(default=500_000, ge=10_000, le=2_000_000)
    document_max_pdf_pages: int = Field(default=200, ge=1, le=200)
    document_storage_dir: Path = Path("var/private-documents")
    mineru_api_base_url: str = "https://mineru.net/api/v4"
    mineru_api_token: SecretStr = SecretStr("")
    mineru_model_version: Literal["pipeline", "vlm"] = "vlm"
    mineru_pdf_is_ocr: bool = True
    mineru_parse_timeout_seconds: int = Field(default=900, ge=60, le=3600)
    document_image_caption_enabled: bool = True
    document_image_caption_model: str = Field(default="qwen3-vl-plus", min_length=1, max_length=128)
    document_image_caption_base_url: str = ""
    document_image_caption_api_key: SecretStr = SecretStr("")
    document_image_caption_timeout_seconds: int = Field(default=90, ge=10, le=300)
    document_image_caption_max_images: int = Field(default=20, ge=1, le=100)
    document_image_caption_max_image_bytes: int = Field(
        default=10 * 1024 * 1024, ge=1024, le=30 * 1024 * 1024
    )
    document_image_caption_max_context_chars: int = Field(default=1200, ge=100, le=8000)
    document_image_caption_max_output_chars: int = Field(default=1200, ge=100, le=4000)
    document_image_caption_concurrency: int = Field(default=2, ge=1, le=4)
    document_image_caption_requests_per_minute: int = Field(default=10, ge=1, le=60)
    document_embedding_model: str = Field(default="text-embedding-v3", min_length=1, max_length=128)
    document_embedding_dimensions: int = Field(default=1024, gt=0, le=4096)
    document_chunk_chars: int = Field(default=1600, ge=200, le=8000)
    document_chunk_overlap_chars: int = Field(default=240, ge=0, le=2000)
    document_retrieval_top_k: int = Field(default=8, ge=1, le=32)
    document_retrieval_max_chunks: int = Field(default=32, ge=1, le=128)
    document_context_max_chars: int = Field(default=24000, ge=2000, le=100000)

    @model_validator(mode="after")
    def validate_document_processing_limits(self) -> "Settings":
        if self.document_chunk_overlap_chars >= self.document_chunk_chars:
            raise ValueError(
                "DOCUMENT_CHUNK_OVERLAP_CHARS must be smaller than DOCUMENT_CHUNK_CHARS"
            )
        if self.document_retrieval_top_k > self.document_retrieval_max_chunks:
            raise ValueError("DOCUMENT_RETRIEVAL_TOP_K cannot exceed DOCUMENT_RETRIEVAL_MAX_CHUNKS")
        return self

    @field_validator("dashscope_base_url")
    @classmethod
    def require_https_dashscope_base(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith("https://"):
            raise ValueError("DASHSCOPE_BASE_URL must use HTTPS.")
        return value

    @field_validator("mineru_api_base_url")
    @classmethod
    def require_https_mineru_base(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith("https://"):
            raise ValueError("MINERU_API_BASE_URL must use HTTPS.")
        return value

    @field_validator("document_image_caption_base_url")
    @classmethod
    def require_https_caption_base(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.startswith("https://"):
            raise ValueError("DOCUMENT_IMAGE_CAPTION_BASE_URL must use HTTPS.")
        return value

    @field_validator("video_audio_oss_endpoint")
    @classmethod
    def require_https_video_oss(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.startswith("https://"):
            raise ValueError("VIDEO_AUDIO_OSS_ENDPOINT must use HTTPS.")
        return value

    @field_validator("question_illustration_oss_endpoint")
    @classmethod
    def require_https_question_illustration_oss(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.startswith("https://"):
            raise ValueError("QUESTION_ILLUSTRATION_OSS_ENDPOINT must use HTTPS.")
        return value

    @property
    def question_illustration_ready(self) -> bool:
        return all(
            (
                self.dashscope_api_key.get_secret_value(),
                self.question_illustration_oss_endpoint,
                self.question_illustration_oss_bucket,
                self.question_illustration_oss_access_key_id.get_secret_value(),
                self.question_illustration_oss_access_key_secret.get_secret_value(),
                self.question_illustration_max_ratio,
            )
        )

    @property
    def document_image_caption_ready(self) -> bool:
        return bool(
            self.document_image_caption_enabled
            and (
                self.document_image_caption_api_key.get_secret_value().strip()
                or self.dashscope_api_key.get_secret_value().strip()
            )
        )

    @property
    def effective_document_image_caption_api_key(self) -> str:
        return (
            self.document_image_caption_api_key.get_secret_value().strip()
            or self.dashscope_api_key.get_secret_value().strip()
        )

    @property
    def effective_document_image_caption_base_url(self) -> str:
        return self.document_image_caption_base_url or self.dashscope_base_url

    @property
    def ai_model(self) -> str:
        """The model recorded with generated jobs and summaries."""
        return self.qwen_model if self.ai_provider == "qwen" else self.deepseek_model

    def quiz_model_policy(self) -> dict:
        # Keep the same explicit global-provider fallback as build_ai. Per-stage
        # overrides never fall back: a missing key is a configuration error.
        provider = self.ai_provider
        if (
            provider == "qwen"
            and not self.dashscope_api_key.get_secret_value()
            and self.deepseek_api_key.get_secret_value()
        ):
            provider = "deepseek"
        elif (
            provider == "deepseek"
            and not self.deepseek_api_key.get_secret_value()
            and self.dashscope_api_key.get_secret_value()
        ):
            provider = "qwen"
        global_model = self.qwen_model if provider == "qwen" else self.deepseek_model
        default = StageModelConfig(
            provider=provider, model=global_model, timeout=self.model_timeout
        )
        stage_defaults = {
            stage: default for stage in ("planning", "sources", "generation", "review", "repair")
        }
        if provider == "qwen":
            # Keep normal generation fast; escalate only when quality repair is needed.
            stage_defaults["repair"] = StageModelConfig(
                provider=provider, model="qwen-plus", timeout=self.repair_model_timeout
            )
        stages = {}
        for stage in ("planning", "sources", "generation", "review", "repair"):
            selected = self.quiz_stage_models.get(stage, stage_defaults[stage])
            if stage in self.quiz_stage_models:
                key = (
                    self.dashscope_api_key if selected.provider == "qwen" else self.deepseek_api_key
                )
                if not key.get_secret_value():
                    raise ValueError(f"Missing API key for configured {stage} model")
            stages[stage] = selected.model_dump()
        return {"version": 1, "stages": stages}
