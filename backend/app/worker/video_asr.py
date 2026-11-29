"""Private audio staging and recoverable DashScope Filetrans jobs."""

from __future__ import annotations

import json
import logging
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

import oss2

from app.config import Settings
from app.db import utcnow
from app.worker.ai import AIError
from app.worker.video_sources import fetch_public_bytes

ASR_MODEL = "qwen-audio-3.1-asr-flash-filetrans"
OBJECT_MAX_AGE_SECONDS = 48 * 60 * 60
logger = logging.getLogger(__name__)


def _storage(settings: Settings):
    if not all(
        (
            settings.video_audio_oss_endpoint,
            settings.video_audio_oss_bucket,
            settings.video_audio_oss_access_key_id.get_secret_value(),
            settings.video_audio_oss_access_key_secret.get_secret_value(),
        )
    ):
        raise AIError("VIDEO_ASR_CONFIGURATION", "音轨转写暂未配置私有存储服务。", False)
    auth = oss2.Auth(
        settings.video_audio_oss_access_key_id.get_secret_value(),
        settings.video_audio_oss_access_key_secret.get_secret_value(),
    )
    bucket = oss2.Bucket(
        auth, settings.video_audio_oss_endpoint, settings.video_audio_oss_bucket, is_cname=False
    )
    return bucket


def _provider(settings: Settings):
    if not settings.dashscope_api_key.get_secret_value() or not settings.video_asr_workspace:
        raise AIError("VIDEO_ASR_CONFIGURATION", "音轨转写暂未配置语音识别服务。", False)
    try:
        import dashscope

        return dashscope.Client(
            api_key=settings.dashscope_api_key.get_secret_value(),
            workspace=settings.video_asr_workspace,
            region=settings.video_asr_region,
            raise_on_error=False,
        )
    except Exception as error:
        raise AIError("VIDEO_ASR_CONFIGURATION", "语音识别服务配置无效。", False) from error


def _job_dict(job) -> dict:
    if hasattr(job, "model_dump"):
        return job.model_dump()
    if isinstance(job, dict):
        return job
    return dict(getattr(job, "__dict__", {}))


def _segments_from_result(url: str) -> list[dict]:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise AIError("VIDEO_ASR_PROVIDER_FAILED", "语音识别结果地址无效。", False)
    try:
        result = json.loads(fetch_public_bytes(url, limit=20 * 1024 * 1024, timeout=20))
    except AIError:
        raise
    except Exception as error:
        raise AIError("VIDEO_ASR_PROVIDER_FAILED", "暂时无法读取语音识别结果。", True) from error
    rows = []
    for transcript in result.get("transcripts", []):
        for sentence in transcript.get("sentences", []):
            text = sentence.get("text", "")
            start = float(sentence.get("begin_time", 0)) / 1000
            end = float(sentence.get("end_time", 0)) / 1000
            if text and end >= start:
                rows.append({"start": round(start, 3), "end": round(end, 3), "text": text.strip()})
    return rows


def transcribe_audio(
    worker, claim, audio_bytes: bytes, metadata: dict, video: dict
) -> list[dict] | None:
    """Submit once, persist task ID, then poll on later worker claims."""
    checkpoint = worker._checkpoint(claim)
    settings: Settings = worker.settings
    bucket = _storage(settings)
    client = _provider(settings)
    storage_key = checkpoint.get("videoAudioObjectKey")
    task_id = checkpoint.get("videoAsrTaskId")
    if not task_id:
        if not audio_bytes or len(audio_bytes) > settings.video_max_audio_bytes:
            raise AIError("VIDEO_AUDIO_TOO_LARGE", "视频音轨超过暂存大小上限。", False)
        storage_key = f"video-asr/{claim.row_id}/{secrets.token_hex(16)}.audio"
        try:
            bucket.put_object(
                storage_key,
                audio_bytes,
                headers={"x-oss-object-acl": "private"},
            )
            signed_url = bucket.sign_url("GET", storage_key, expires=60 * 60, slash_safe=False)
            job = client.audio.asr.jobs.create(
                model=ASR_MODEL,
                file_urls=[signed_url],
                parameters={"language_hints": ["zh"]},
            )
        except Exception as error:
            try:
                bucket.delete_object(storage_key)
            except oss2.exceptions.OssError as cleanup_error:
                logger.warning("video audio cleanup failed error=%s", type(cleanup_error).__name__)
            raise AIError(
                "VIDEO_ASR_PROVIDER_FAILED", "语音识别任务提交失败，请稍后重试。", True
            ) from error
        data = _job_dict(job)
        task_id = data.get("task_id") or data.get("output", {}).get("task_id")
        if not task_id:
            try:
                bucket.delete_object(storage_key)
            except oss2.exceptions.OssError as cleanup_error:
                logger.warning("video audio cleanup failed error=%s", type(cleanup_error).__name__)
            raise AIError("VIDEO_ASR_PROVIDER_FAILED", "语音识别服务未返回任务编号。", True)
        worker._update_checkpoint(
            claim,
            videoAsrTaskId=str(task_id),
            videoAsrModel=ASR_MODEL,
            videoAudioObjectKey=storage_key,
            videoAudioExpiresAt=(utcnow() + timedelta(seconds=OBJECT_MAX_AGE_SECONDS)).isoformat(),
            videoAsrSubmitted=True,
        )
        worker._set_phase(claim, "TRANSCRIBING_AUDIO")
        return None

    try:
        job = client.audio.asr.jobs.fetch(task_id=str(task_id))
    except Exception as error:
        raise AIError("VIDEO_ASR_PROVIDER_FAILED", "语音识别状态暂时无法读取。", True) from error
    data = _job_dict(job)
    output = data.get("output") or {}
    status = str(data.get("status") or output.get("task_status") or "").upper()
    if status in {"PENDING", "RUNNING"}:
        worker._set_phase(claim, "TRANSCRIBING_AUDIO")
        raise AIError("VIDEO_ASR_PENDING", "音轨正在由语音识别服务转写。", True)
    if status != "SUCCEEDED":
        if storage_key:
            try:
                bucket.delete_object(storage_key)
            except oss2.exceptions.OssError as cleanup_error:
                logger.warning("video audio cleanup failed error=%s", type(cleanup_error).__name__)
        raise AIError("VIDEO_ASR_PROVIDER_FAILED", "语音识别服务未能完成该音轨。", False)
    results = output.get("results") or data.get("results") or []
    result_url = next(
        (
            item.get("transcription_url")
            for item in results
            if item.get("subtask_status", "SUCCEEDED") == "SUCCEEDED"
            and item.get("transcription_url")
        ),
        None,
    )
    if not result_url:
        raise AIError("VIDEO_ASR_PROVIDER_FAILED", "音轨中没有可用语音转写内容。", False)
    rows = _segments_from_result(result_url)
    try:
        if storage_key:
            bucket.delete_object(storage_key)
    except oss2.exceptions.OssError as cleanup_error:
        # Object lifecycle expiration is the final cleanup boundary.
        logger.warning("video audio cleanup failed error=%s", type(cleanup_error).__name__)
    if not rows:
        raise AIError("VIDEO_NO_SPEECH", "视频没有识别到可用于出题的语音内容。", False)
    worker._update_checkpoint(
        claim,
        videoAsrTaskId=None,
        videoAudioObjectKey=None,
        videoTranscriptStatus="READY",
        videoTranscriptSegments=rows,
        videoTranscriptSource="video_asr",
    )
    return rows


def delete_staged_audio(settings: Settings, storage_key: str | None) -> None:
    if not storage_key:
        return
    try:
        bucket = _storage(settings)
        bucket.delete_object(storage_key)
    except (oss2.exceptions.OssError, OSError) as cleanup_error:
        # The configured OSS lifecycle policy is the fallback for cleanup failure.
        logger.warning("video audio cleanup failed error=%s", type(cleanup_error).__name__)
