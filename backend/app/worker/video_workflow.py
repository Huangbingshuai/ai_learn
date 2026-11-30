"""Isolated source-grounded video quiz generation graph."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.domain.quizzes import MAX_WHOLE_DOCUMENT_QUESTIONS, Question, Takeaway
from app.domain.topics import live_topic_key, normalize
from app.worker.ai import AIError
from app.worker.quality import GroundedReview, evaluate_review
from app.worker.video_asr import transcribe_audio
from app.worker.video_sources import (
    alapi_transcript_segments,
    extract_douyin_audio_from_info,
    extract_public_video,
    fetch_public_bytes,
    parse_caption,
    poll_alapi_video_transcript,
    resolve_video_redirects,
    submit_alapi_video_transcript,
)

if TYPE_CHECKING:
    from app.worker.queue import Worker, _Claim

logger = logging.getLogger(__name__)


class VideoState(TypedDict):
    checkpoint: dict
    question: str
    video: NotRequired[dict]
    transcript: NotRequired[list[dict]]
    evidence: NotRequired[list[dict]]
    assessment: NotRequired[dict]
    topic: NotRequired[dict]
    candidate: NotRequired[dict]
    quiz: NotRequired[dict]
    result: NotRequired[dict]


@dataclass(frozen=True)
class VideoContext:
    worker: Worker
    claim: _Claim


def _caption_segments(info: dict) -> list[dict]:
    tracks = []
    for captions in (info.get("subtitles") or {}, info.get("automatic_captions") or {}):
        for language in ("zh-Hans", "zh-CN", "zh", "chi", "Chinese", "en"):
            if language in captions:
                tracks.extend(captions[language])
    tracks.extend(
        item
        for language, values in (info.get("subtitles") or {}).items()
        if language not in {"zh-Hans", "zh-CN", "zh", "chi", "Chinese", "en"}
        for item in values
    )
    for track in tracks:
        extension = track.get("ext", "")
        if extension not in {"vtt", "srt", "json3", "json"}:
            continue
        url = track.get("url")
        if not isinstance(url, str):
            continue
        try:
            raw = fetch_public_bytes(url, limit=5 * 1024 * 1024).decode("utf-8", errors="replace")
            segments = parse_caption(raw, extension)
        except AIError:
            continue
        if sum(len(item["text"]) for item in segments) >= 100:
            return segments
    return []


PLATFORM_TITLES = {
    "BILIBILI": "哔哩哔哩视频",
    "DOUYIN": "抖音视频",
    "KUAISHOU": "快手视频",
    "XIAOHONGSHU": "小红书视频",
}


def _video_info(worker: Worker, claim: _Claim, checkpoint: dict) -> tuple[dict, dict | None]:
    saved = checkpoint.get("videoMetadata")
    source = checkpoint.get("video")
    if not isinstance(source, dict) or not source.get("url"):
        raise AIError("VIDEO_INVALID_LINK", "视频作业缺少有效链接。", False)

    if (
        isinstance(saved, dict)
        and saved.get("url")
        and saved.get("title")
        and isinstance(checkpoint.get("videoTranscriptSegments"), list)
        and checkpoint["videoTranscriptSegments"]
    ):
        return saved, None

    if isinstance(saved, dict) and saved.get("url") and saved.get("title"):
        return saved, None
    worker._set_phase(claim, "RESOLVING_VIDEO")
    safe_url = resolve_video_redirects(source["url"])
    info = extract_public_video(
        safe_url,
        max_duration_seconds=worker.settings.video_max_duration_minutes * 60,
        max_audio_bytes=worker.settings.video_max_audio_bytes,
    )
    duration = float(info.get("duration") or 0)
    if duration > worker.settings.video_max_duration_minutes * 60:
        raise AIError("VIDEO_TOO_LONG", "视频时长超过配置的处理上限。", False)
    platform = source.get("platform")
    platform_title = PLATFORM_TITLES.get(platform, "公开视频")
    title = str(info.get("title") or platform_title)[:200]
    # Keep evidence links on the host that passed the redirect allowlist. Extractor
    # metadata can contain a different URL and should not become a user-facing link.
    metadata = {"url": safe_url, "title": title, "duration": duration, "platform": platform}
    worker._update_checkpoint(claim, videoMetadata=metadata)
    return metadata, info


def _prepare_public_video(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    checkpoint = worker._checkpoint(claim)
    video, info = _video_info(worker, claim, checkpoint)
    checkpoint = worker._checkpoint(claim)
    cached = checkpoint.get("videoTranscriptSegments")
    if isinstance(cached, list) and cached:
        return {"video": video, "transcript": cached}
    if checkpoint.get("videoAsrTaskId") and checkpoint.get("videoCaptionsChecked"):
        segments = transcribe_audio(worker, claim, b"", video, checkpoint["video"])
        if segments is None:
            raise AIError("VIDEO_ASR_PENDING", "音轨正在由语音识别服务转写。", True)
        return {"video": video, "transcript": segments}
    worker._set_phase(claim, "READING_CAPTIONS")
    source = checkpoint["video"]
    safe_url = resolve_video_redirects(source["url"])
    if info is None:
        info = extract_public_video(
            safe_url,
            max_duration_seconds=worker.settings.video_max_duration_minutes * 60,
            max_audio_bytes=worker.settings.video_max_audio_bytes,
        )
    captions = _caption_segments(info)
    source_type = "video_subtitle"
    if captions:
        segments = captions
    else:
        # Bilibili keeps its native subtitle path first; ALAPI is the next
        # provider only when public extraction yielded no usable captions.
        if (
            source.get("platform") == "BILIBILI"
            and worker.settings.alapi_token.get_secret_value()
        ):
            return _prepare_alapi_video(state, runtime, "BILIBILI")
        source_type = "video_asr"
        worker._update_checkpoint(claim, videoCaptionsChecked=True)
        worker._set_phase(claim, "TRANSCRIBING_AUDIO")
        current = worker._checkpoint(claim)
        if current.get("videoAsrTaskId"):
            segments = transcribe_audio(worker, claim, b"", video, source)
            if segments is None:
                raise AIError("VIDEO_ASR_PENDING", "音轨正在由语音识别服务转写。", True)
        else:
            if source.get("platform") == "DOUYIN":
                data = extract_douyin_audio_from_info(
                    info,
                    max_duration_seconds=worker.settings.video_max_duration_minutes * 60,
                    max_audio_bytes=worker.settings.video_max_audio_bytes,
                )
            else:
                audio = extract_public_video(
                    safe_url,
                    audio=True,
                    max_duration_seconds=worker.settings.video_max_duration_minutes * 60,
                    max_audio_bytes=worker.settings.video_max_audio_bytes,
                )
                data = audio.get("_audio_bytes")
            if not isinstance(data, bytes) or not data:
                raise AIError("VIDEO_AUDIO_UNAVAILABLE", "该视频没有可读取的音轨。", False)
            segments = transcribe_audio(worker, claim, data, video, source)
            if segments is None:
                raise AIError("VIDEO_ASR_PENDING", "音轨正在由语音识别服务转写。", True)
    if not segments:
        raise AIError("VIDEO_NO_SPEECH", "视频没有可用于学习的字幕或语音内容。", False)
    segments = [
        item
        for item in segments
        if 0
        <= float(item.get("start", -1))
        <= float(item.get("end", -1))
        <= float(video.get("duration", 0))
    ]
    if not segments:
        raise AIError("VIDEO_NO_SPEECH", "视频字幕或转写的时间戳无效。", False)
    if sum(len(item.get("text", "")) for item in segments) > 500_000:
        raise AIError("VIDEO_TRANSCRIPT_TOO_LARGE", "视频转写内容超过处理上限。", False)
    worker._update_checkpoint(
        claim, videoTranscriptSegments=segments, videoTranscriptSource=source_type
    )
    return {"video": video, "transcript": segments}


def _prepare_alapi_video(
    state: VideoState, runtime: Runtime[VideoContext], expected_platform: str
) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    checkpoint = worker._checkpoint(claim)
    source = checkpoint.get("video")
    if not isinstance(source, dict) or not source.get("url"):
        raise AIError("VIDEO_INVALID_LINK", "视频作业缺少有效链接。", False)
    if source.get("platform") != expected_platform:
        raise AIError("VIDEO_INVALID_LINK", "视频平台与解析子路由不匹配。", False)

    saved = checkpoint.get("videoMetadata")
    cached_segments = checkpoint.get("videoTranscriptSegments")
    if (
        isinstance(saved, dict)
        and saved.get("url")
        and saved.get("title")
        and isinstance(cached_segments, list)
        and cached_segments
    ):
        return {"video": saved, "transcript": cached_segments}

    token = worker.settings.alapi_token.get_secret_value()
    task_id = checkpoint.get("videoAlapiTaskId")
    if not token and not task_id:
        return _prepare_public_video(state, runtime)
    if not token:
        raise AIError("VIDEO_PARSER_CONFIGURATION", "缺少查询 ALAPI 转写任务的 Token。", False)

    if task_id:
        worker._set_phase(claim, "TRANSCRIBING_AUDIO")
        data = poll_alapi_video_transcript(str(task_id), token)
    else:
        worker._set_phase(claim, "RESOLVING_VIDEO")
        # Give ALAPI the platform share URL directly so short-link handling remains
        # inside this platform's parser branch.
        data = submit_alapi_video_transcript(source["url"], token)

    status = str(data.get("status") or "").strip().lower()
    task_id = data.get("task_id") or task_id
    try:
        duration = float(data.get("duration") or (saved or {}).get("duration") or 0)
    except (ValueError, TypeError):
        duration = float((saved or {}).get("duration") or 0)
    title = str(
        data.get("title") or (saved or {}).get("title") or PLATFORM_TITLES[expected_platform]
    )[:200]
    video = {
        "url": source["url"],
        "title": title,
        "duration": duration,
        "platform": expected_platform,
    }
    if duration > worker.settings.video_max_duration_minutes * 60:
        raise AIError("VIDEO_TOO_LONG", "视频时长超过配置的处理上限。", False)

    if status in {"processing", "pending", "running", "queued"}:
        if not task_id:
            raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 未返回可查询的任务编号。", False)
        worker._update_checkpoint(claim, videoMetadata=video, videoAlapiTaskId=str(task_id))
        worker._set_phase(claim, "TRANSCRIBING_AUDIO")
        raise AIError("VIDEO_ASR_PENDING", "视频口播内容正在提取。", True)
    if status in {"failed", "error", "cancelled", "canceled"}:
        raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 未能完成该视频的口播提取。", False)

    segments = alapi_transcript_segments(data)
    if not segments:
        raise AIError("VIDEO_NO_SPEECH", "ALAPI 未提取到可用于学习的口播内容。", False)
    if duration <= 0:
        duration = max(float(segment["end"]) for segment in segments)
        video["duration"] = duration
    if duration > worker.settings.video_max_duration_minutes * 60:
        raise AIError("VIDEO_TOO_LONG", "视频时长超过配置的处理上限。", False)
    worker._update_checkpoint(
        claim,
        videoMetadata=video,
        videoAlapiTaskId=None,
        videoTranscriptSegments=segments,
        videoTranscriptSource="video_asr",
    )
    return {"video": video, "transcript": segments}


def prepare_bilibili_video(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    try:
        return _prepare_public_video(state, runtime)
    except AIError as error:
        worker = runtime.context.worker
        if (
            error.code == "VIDEO_UNAVAILABLE"
            and worker.settings.alapi_token.get_secret_value()
        ):
            return _prepare_alapi_video(state, runtime, "BILIBILI")
        raise


def prepare_douyin_video(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    return _prepare_alapi_video(state, runtime, "DOUYIN")


def prepare_kuaishou_video(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    return _prepare_alapi_video(state, runtime, "KUAISHOU")


def prepare_xiaohongshu_video(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    return _prepare_alapi_video(state, runtime, "XIAOHONGSHU")


def unsupported_video_source(_state: VideoState, _runtime: Runtime[VideoContext]) -> dict:
    raise AIError("VIDEO_PLATFORM_UNSUPPORTED", "暂不支持该视频平台。", False)


def _video_platform_route(state: VideoState) -> str:
    source = state.get("checkpoint", {}).get("video")
    platform = source.get("platform") if isinstance(source, dict) else None
    return {
        "BILIBILI": "prepare_bilibili_video",
        "DOUYIN": "prepare_douyin_video",
        "KUAISHOU": "prepare_kuaishou_video",
        "XIAOHONGSHU": "prepare_xiaohongshu_video",
    }.get(platform, "unsupported_video_source")


def _evidence(video: dict, transcript: list[dict], source_type: str) -> list[dict]:
    evidence = []
    parts: list[dict] = []
    text_size = 0
    for segment in transcript:
        text = re.sub(r"\s+", " ", str(segment.get("text", ""))).strip()
        if not text:
            continue
        if parts and text_size + len(text) > 1100:
            evidence.append(_evidence_item(video, parts, source_type, len(evidence)))
            parts, text_size = [], 0
        parts.append(
            {
                "text": text,
                "start": float(segment.get("start", 0)),
                "end": float(segment.get("end", segment.get("start", 0))),
            }
        )
        text_size += len(text)
    if parts:
        evidence.append(_evidence_item(video, parts, source_type, len(evidence)))
    return evidence[:128]


def _evidence_item(video: dict, parts: list[dict], source_type: str, index: int) -> dict:
    start, end = parts[0]["start"], parts[-1]["end"]
    text = " ".join(part["text"] for part in parts)[:1600]
    return {
        "evidenceId": f"v{index + 1:03d}",
        "sourceTitle": video["title"],
        "sourceType": source_type,
        "sourceOrganization": "视频字幕" if source_type == "video_subtitle" else "音轨转写",
        "sourceUrl": video["url"],
        "location": f"{start // 60:02.0f}:{start % 60:02.0f}–{end // 60:02.0f}:{end % 60:02.0f}",
        "startTime": start,
        "endTime": end,
        "text": text,
    }


def assess_video_evidence(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    checkpoint = worker._checkpoint(claim)
    cached_topic = checkpoint.get("videoTopic")
    if isinstance(cached_topic, dict) and isinstance(cached_topic.get("evidence"), list):
        return {"topic": cached_topic, "evidence": cached_topic["evidence"]}
    source_type = checkpoint.get("videoTranscriptSource", "video_subtitle")
    evidence = _evidence(state["video"], state["transcript"], source_type)
    if not evidence:
        raise AIError("VIDEO_EVIDENCE_INSUFFICIENT", "视频没有足够的有效学习内容。", False)
    question = state["question"].strip() or "学习视频中清晰讲解的核心知识"
    assessment = worker._model_call(
        claim,
        worker.ai.assess_video_evidence,
        question,
        f"仅根据视频《{state['video']['title']}》中的字幕或音轨转写学习。",
        evidence,
        slots_needed=3,
        phase="READING_CAPTIONS",
    )
    source_ids = {item["evidenceId"] for item in evidence}
    relevant = set(assessment.get("relevantEvidenceIds", []))
    points = assessment.get("supportedPoints", [])
    if not assessment.get("isRelevant") or not relevant or not points:
        raise AIError("VIDEO_EVIDENCE_INSUFFICIENT", "视频中没有足够清晰且互不重复的考点。", False)
    if not relevant <= source_ids or any(
        not set(point.get("evidenceIds", [])) <= relevant for point in points
    ):
        raise AIError("PROVIDER_INVALID_OUTPUT", "视频证据核验结果无效，请稍后重试。", True)
    relevant_evidence = [item for item in evidence if item["evidenceId"] in relevant]
    learning_points = []
    seen = set()
    for point in points:
        normalized = normalize(point["point"])
        if normalized and normalized not in seen:
            seen.add(normalized)
            learning_points.append({"point": point["point"], "evidenceIds": point["evidenceIds"]})
    topic = {
        "topicKey": live_topic_key(state["video"]["title"]),
        "title": state["video"]["title"],
        "version": "video-v1",
        "sourceType": "VIDEO",
        "scope": question,
        "originalInput": question,
        "maximumQuestions": MAX_WHOLE_DOCUMENT_QUESTIONS,
        "learningPoints": learning_points,
        "evidence": relevant_evidence,
    }
    worker._update_checkpoint(claim, videoEvidence=topic["evidence"], videoTopic=topic)
    return {"assessment": assessment, "evidence": topic["evidence"], "topic": topic}


def generate_video_quiz(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    topic = state.get("topic") or worker._checkpoint(claim).get("videoTopic")
    if not isinstance(topic, dict):
        raise AIError("VIDEO_EVIDENCE_INSUFFICIENT", "视频证据已不可用，请重新提交链接。", False)
    count = min(MAX_WHOLE_DOCUMENT_QUESTIONS, len(topic.get("learningPoints", [])))
    if count < 1:
        raise AIError("VIDEO_EVIDENCE_INSUFFICIENT", "视频没有可用于出题的考点。", False)
    checkpoint = worker._checkpoint(claim)
    cached = checkpoint.get("videoCandidate")
    if isinstance(cached, dict):
        return {"topic": topic, "candidate": cached}
    candidate = worker._model_call(
        claim,
        worker.ai.generate_rag_grounded,
        topic,
        count,
        slots_needed=2,
        phase="GENERATING",
        operation_kwargs={"maximum_questions": MAX_WHOLE_DOCUMENT_QUESTIONS},
    )
    worker._update_checkpoint(claim, videoCandidate=candidate)
    return {"topic": topic, "candidate": candidate}


def validate_and_review_video(state: VideoState, runtime: Runtime[VideoContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    topic = state.get("topic") or worker._checkpoint(claim).get("videoTopic")
    cached_result = worker._checkpoint(claim).get("videoApproved")
    if isinstance(cached_result, dict):
        return cached_result
    raw = state.get("candidate") or worker._checkpoint(claim).get("videoCandidate")
    if not isinstance(topic, dict) or not isinstance(raw, dict):
        raise AIError(
            "VIDEO_EVIDENCE_INSUFFICIENT", "视频题目检查点不完整，请重新提交链接。", False
        )
    source_ids = {item["evidenceId"] for item in topic["evidence"]}
    questions, stems = [], set()
    for item in raw.get("questions", [])[:MAX_WHOLE_DOCUMENT_QUESTIONS]:
        try:
            question = Question.model_validate(item).model_dump(mode="json")
        except (TypeError, ValueError):
            continue
        stem = normalize(question["stem"])
        if (
            stem
            and stem not in stems
            and set(question["evidenceIds"]) <= source_ids
            and len(question["evidenceIds"]) == len(set(question["evidenceIds"]))
        ):
            questions.append(question)
            stems.add(stem)
    takeaways = []
    for item in raw.get("takeaways", []):
        try:
            takeaway = Takeaway.model_validate(item).model_dump(mode="json")
        except (TypeError, ValueError):
            continue
        if set(takeaway["evidenceIds"]) <= source_ids:
            takeaways.append(takeaway)
    candidate = {**raw, "questions": questions, "takeaways": takeaways[:8]}
    quiz, _issues = worker._validate_structure(
        topic,
        candidate,
        allow_partial=True,
        minimum_questions=1,
        maximum_questions=MAX_WHOLE_DOCUMENT_QUESTIONS,
        strict_options=False,
    )
    if quiz is None:
        raise AIError("VIDEO_QUALITY_FAILED", "视频证据不足以生成结构合格的题目。", False)
    worker._set_phase(claim, "VERIFYING")
    verdict = worker._model_call(
        claim,
        worker.ai.review_grounded,
        topic,
        quiz,
        phase="VERIFYING",
    )
    data = verdict.model_dump(by_alias=True)
    known = {item["questionId"] for item in quiz["questions"]}
    returned = {item.get("questionId") for item in data.get("questions", [])}
    data["questions"] = [
        *(item for item in data.get("questions", []) if item.get("questionId") in known),
        *(
            {
                "questionId": question_id,
                "learningValue": False,
                "unambiguous": False,
                "options": [],
                "duplicateOf": None,
            }
            for question_id in known - returned
        ),
    ]
    takeaway_indexes = set(range(len(quiz["takeaways"])))
    returned_takeaways = {item.get("index") for item in data.get("takeaways", [])}
    data["takeaways"] = [
        *data.get("takeaways", []),
        *({"index": index, "citations": []} for index in takeaway_indexes - returned_takeaways),
    ]
    review = GroundedReview.model_validate(data)
    result = evaluate_review(
        topic, quiz, review, known_question_ids=[item["questionId"] for item in quiz["questions"]]
    )
    approved = result.quiz
    if approved is None:
        if not result.passed_questions or not result.passed_takeaways:
            raise AIError("VIDEO_QUALITY_FAILED", "没有题目通过视频依据和质量核验。", False)
        approved, _issues = worker._validate_structure(
            topic,
            {**quiz, "questions": result.passed_questions, "takeaways": result.passed_takeaways},
            allow_partial=True,
            minimum_questions=1,
            maximum_questions=MAX_WHOLE_DOCUMENT_QUESTIONS,
            strict_options=False,
        )
        if approved is None:
            raise AIError("VIDEO_QUALITY_FAILED", "没有题目通过视频依据和质量核验。", False)
    # Keep the platform title as source metadata only. The approved quiz title is
    # generated from the transcript-backed learning points and is what users see.
    topic = {**topic, "title": approved["title"]}
    result = {"topic": topic, "quiz": approved, "evidence": topic["evidence"]}
    worker._update_checkpoint(claim, videoApproved=result)
    return result


def build_video_graph():
    graph = StateGraph(VideoState, context_schema=VideoContext)
    graph.add_node("prepare_bilibili_video", prepare_bilibili_video)
    graph.add_node("prepare_douyin_video", prepare_douyin_video)
    graph.add_node("prepare_kuaishou_video", prepare_kuaishou_video)
    graph.add_node("prepare_xiaohongshu_video", prepare_xiaohongshu_video)
    graph.add_node("unsupported_video_source", unsupported_video_source)
    graph.add_node("assess_video_evidence", assess_video_evidence)
    graph.add_node("generate_video_quiz", generate_video_quiz)
    graph.add_node("validate_and_review_video", validate_and_review_video)
    graph.add_conditional_edges(
        START,
        _video_platform_route,
        {
            "prepare_bilibili_video": "prepare_bilibili_video",
            "prepare_douyin_video": "prepare_douyin_video",
            "prepare_kuaishou_video": "prepare_kuaishou_video",
            "prepare_xiaohongshu_video": "prepare_xiaohongshu_video",
            "unsupported_video_source": "unsupported_video_source",
        },
    )
    for node in (
        "prepare_bilibili_video",
        "prepare_douyin_video",
        "prepare_kuaishou_video",
        "prepare_xiaohongshu_video",
    ):
        graph.add_edge(node, "assess_video_evidence")
    graph.add_edge("assess_video_evidence", "generate_video_quiz")
    graph.add_edge("generate_video_quiz", "validate_and_review_video")
    graph.add_edge("validate_and_review_video", END)
    return graph.compile()


VIDEO_GENERATION_GRAPH = build_video_graph()
