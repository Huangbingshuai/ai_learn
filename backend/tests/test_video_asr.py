import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.worker import video_asr
from app.worker.ai import AIError


class FakeBucket:
    def __init__(self, *_args, **_kwargs):
        self.objects = {}
        self.put_headers = None
        self.signed_url_expiry = None
        self.deleted = []

    def put_object(self, key, data, headers=None):
        self.objects[key] = data
        self.put_headers = headers

    def sign_url(self, method, key, **_kwargs):
        assert method == "GET"
        assert key in self.objects
        self.signed_url_expiry = _kwargs["expires"]
        return "https://private.example/audio?signature=fake"

    def delete_object(self, key):
        self.deleted.append(key)
        self.objects.pop(key, None)


class FakeWorker:
    def __init__(self, settings):
        self.settings = settings
        self.checkpoint = {}
        self.phases = []

    def _checkpoint(self, _claim):
        return dict(self.checkpoint)

    def _update_checkpoint(self, _claim, **kwargs):
        self.checkpoint.update(kwargs)

    def _set_phase(self, _claim, phase):
        self.phases.append(phase)


def configured_settings():
    return Settings(
        _env_file=None,
        dashscope_api_key="test-api-key",
        video_asr_workspace="test-workspace",
        video_audio_oss_endpoint="https://oss-cn-beijing.aliyuncs.com",
        video_audio_oss_bucket="private-audio",
        video_audio_oss_access_key_id="test-access-id",
        video_audio_oss_access_key_secret="test-access-secret",
    )


def install_fakes(monkeypatch, jobs):
    bucket = FakeBucket()
    buckets = [bucket]
    monkeypatch.setattr(video_asr.oss2, "Auth", lambda *_args: object())
    monkeypatch.setattr(
        video_asr.oss2,
        "Bucket",
        lambda *_args, **_kwargs: bucket,
    )
    client = SimpleNamespace(audio=SimpleNamespace(asr=SimpleNamespace(jobs=jobs)))
    monkeypatch.setattr("dashscope.Client", lambda **_kwargs: client)
    return buckets


def test_asr_submission_persists_task_then_polls_and_cleans_private_audio(monkeypatch):
    class Jobs:
        def create(self, **kwargs):
            assert kwargs["file_urls"] == ["https://private.example/audio?signature=fake"]
            return {"task_id": "task-123"}

        def fetch(self, *, task_id):
            assert task_id == "task-123"
            return {
                "status": "SUCCEEDED",
                "output": {
                    "results": [
                        {
                            "subtask_status": "SUCCEEDED",
                            "transcription_url": "https://results.example/transcript.json",
                        }
                    ]
                },
            }

    buckets = install_fakes(monkeypatch, Jobs())
    monkeypatch.setattr(
        video_asr,
        "fetch_public_bytes",
        lambda *_args, **_kwargs: json.dumps(
            {
                "transcripts": [
                    {"sentences": [{"text": "音轨内容", "begin_time": 1000, "end_time": 2400}]}
                ]
            }
        ).encode(),
    )
    fixed_now = datetime(2026, 11, 29, tzinfo=UTC)
    monkeypatch.setattr(video_asr, "utcnow", lambda: fixed_now)
    worker = FakeWorker(configured_settings())
    claim = SimpleNamespace(row_id="job-123")

    assert video_asr.transcribe_audio(worker, claim, b"audio-bytes", {}, {}) is None
    assert worker.checkpoint["videoAsrTaskId"] == "task-123"
    assert worker.checkpoint["videoAudioObjectKey"].startswith("video-asr/job-123/")
    assert buckets[0].put_headers == {"x-oss-object-acl": "private"}
    assert buckets[0].signed_url_expiry == 60 * 60
    assert worker.checkpoint["videoAudioExpiresAt"] == (fixed_now + timedelta(hours=48)).isoformat()
    object_key = worker.checkpoint["videoAudioObjectKey"]

    # A fresh worker can resume polling from the durable checkpoint after restart.
    restarted_worker = FakeWorker(configured_settings())
    restarted_worker.checkpoint = dict(worker.checkpoint)
    segments = video_asr.transcribe_audio(restarted_worker, claim, b"", {}, {})
    assert segments == [{"start": 1.0, "end": 2.4, "text": "音轨内容"}]
    assert restarted_worker.checkpoint["videoTranscriptSource"] == "video_asr"
    assert restarted_worker.checkpoint["videoAsrTaskId"] is None
    assert buckets[0].deleted == [object_key]


def test_asr_pending_task_is_polled_without_resubmission(monkeypatch):
    class Jobs:
        creates = 0

        def create(self, **_kwargs):
            self.creates += 1
            return {"task_id": "task-pending"}

        def fetch(self, *, task_id):
            assert task_id == "task-pending"
            return {"status": "RUNNING"}

    jobs = Jobs()
    install_fakes(monkeypatch, jobs)
    worker = FakeWorker(configured_settings())
    claim = SimpleNamespace(row_id="job-456")

    assert video_asr.transcribe_audio(worker, claim, b"audio-bytes", {}, {}) is None
    with pytest.raises(AIError) as error:
        video_asr.transcribe_audio(worker, claim, b"", {}, {})
    assert error.value.code == "VIDEO_ASR_PENDING"
    assert jobs.creates == 1
    assert worker.phases[-1] == "TRANSCRIBING_AUDIO"


def test_asr_rejects_oversize_audio_before_staging(monkeypatch):
    buckets = install_fakes(monkeypatch, SimpleNamespace(create=lambda **_kwargs: {}))
    settings = configured_settings().model_copy(update={"video_max_audio_bytes": 1_000_000})
    worker = FakeWorker(settings)

    with pytest.raises(AIError) as error:
        video_asr.transcribe_audio(
            worker, SimpleNamespace(row_id="job-large"), b"x" * 1_000_001, {}, {}
        )

    assert error.value.code == "VIDEO_AUDIO_TOO_LARGE"
    assert buckets[0].objects == {}


def test_asr_terminal_provider_failure_deletes_staged_audio(monkeypatch):
    class Jobs:
        def create(self, **_kwargs):
            return {"task_id": "task-failed"}

        def fetch(self, *, task_id):
            assert task_id == "task-failed"
            return {"status": "FAILED"}

    buckets = install_fakes(monkeypatch, Jobs())
    worker = FakeWorker(configured_settings())
    claim = SimpleNamespace(row_id="job-failed")

    assert video_asr.transcribe_audio(worker, claim, b"audio-bytes", {}, {}) is None
    object_key = worker.checkpoint["videoAudioObjectKey"]
    with pytest.raises(AIError) as error:
        video_asr.transcribe_audio(worker, claim, b"", {}, {})

    assert error.value.code == "VIDEO_ASR_PROVIDER_FAILED"
    assert buckets[0].deleted == [object_key]
