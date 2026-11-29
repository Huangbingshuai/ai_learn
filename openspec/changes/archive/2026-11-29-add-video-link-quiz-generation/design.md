# Design

## Context

See proposal.md for motivation. The backend already has durable `GenerationJob` records with source, idempotency digest, checkpoints, worker leases, retry budgets and a common quiz publication boundary. The worker currently dispatches `TOPIC` to the search graph and `RAG` to its independent graph. The generation request accepts an 80-character topic and explicit document reference; the client has no video route.

The reference project uses yt-dlp for general video information, has a dedicated public-link Douyin resolver and parses subtitle tracks into timestamped segments. Its AI analysis currently uses platform subtitles only. The main project does not yet depend on yt-dlp or a speech recognition SDK.

## Goals / Non-Goals

**Goals:**
- Detect a supported video link in the existing free-text request on the server, without adding a route selector.
- Keep source acquisition, transcript preparation and evidence assessment in an independent video graph.
- Reuse the existing durable job lifecycle and common normalized quiz publication boundary.
- Support subtitle-first processing and recoverable asynchronous ASR when subtitles are unavailable.
- Keep audio temporary, return timestamped evidence, and enforce bounded runtime, size and question count.

**Non-Goals:**
- Downloading video files for users, batch downloads, comments/danmaku, playlists, private or login-gated media, or arbitrary-site crawling.
- Replacing the web-search or document-RAG graphs, or changing their topic/question-count policies.
- Requiring a new mini-program button or a user-selected source mode.

## Decisions

### Classify the source before queueing, using deterministic URL rules

The API will treat a document reference as the existing explicit RAG input. Otherwise it will extract and normalize at most one recognized video URL from the existing text input. Exact allowlisted Bilibili, Douyin, Kuaishou and Xiaohongshu hosts and their documented share-link hosts map to `VIDEO`; recognized video hosts outside the first-release allowlist return an unsupported-platform result; ordinary text remains `TOPIC`. No model call is used to classify a URL.

A supported URL may be accompanied by one short learning question; the normalized URL and question are both bound into the job digest and checkpoint. Increase the transport bound for raw input enough to accept a full share URL, while retaining the current 80-character semantic limit for ordinary topics. The API remains backward-compatible for existing clients and does not require a video source flag.

**Alternative considered:** Add a video mode button or accept a client-provided `VIDEO` selector. This adds a second source of truth and contradicts the no-button, implicit-routing requirement.

### Add an independent VIDEO graph and dispatch branch

Add `VIDEO` as a durable generation source and dispatch it to a compiled video-specific LangGraph. Its nodes cover URL validation, metadata and subtitle acquisition, optional ASR, transcript segmentation, evidence-based question planning, generation, validation and repair. The branch must not call search or document retrieval nodes. It returns the same normalized topic, quiz and evidence shape consumed by the existing persistence boundary; source-specific evidence remains linked to the source video and transcript time range.

Reuse pure question-shape validators and publication helpers only where their contracts do not encode another source's routing or minimum question count. The video graph publishes 1–24 validated questions; ordinary search and RAG retain their own current rules.

**Alternative considered:** Feed transcript chunks into the search or RAG graph. That would blur the evidence boundary and risks accidental cross-source fallback.

### Use isolated platform resolvers with an ALAPI fallback

Give Bilibili, Douyin, Kuaishou and Xiaohongshu separate parser nodes in the VIDEO graph. Bilibili first uses the bounded yt-dlp subtitle/media adapter and, if public extraction fails or yields no usable captions, submits the original share URL to ALAPI 109. Douyin, Kuaishou and Xiaohongshu each use ALAPI 109 as their preferred transcript parser and only fall back to their own public anonymous path when ALAPI is not configured. The ALAPI async task ID is checkpointed and polled on the existing worker lifecycle.

Douyin's public anonymous fallback remains isolated: resolve the short link to an aweme ID, request the public `iesdouyin.com/web/api/v2/aweme/iteminfo/` endpoint first, and fall back to the public `iesdouyin.com/share/video/{id}/` page when the API response is empty, encrypted, or otherwise lacks video metadata. Normalize `playwm`/`playw` path segments to `play` while preserving the signed query string, then extract only the audio needed for ASR. Reuse the user's `free-video-downloader` parser structure without its download UI or full-video download behavior.

Each platform's adapter must not fall through to another platform's parser. No adapter may use platform cookies, solve or bypass WAF/verification challenges, synthesize encrypted signatures, or access DRM/private content. Treat `iesdouyin.com` as an undocumented and changeable interface: keep a captured-response parser, bounded response limits, exact host checks, redirect validation, and a clear fallback path. Do not treat danmaku/comments as subtitles.

The supported-sites index is useful for discovery but does not guarantee an extractor works for every URL; parser failures are explicit and observable.

**Alternative considered:** Enable all yt-dlp extractors as a product promise. Their upstream support list is broad and changes over time, while individual sites can require account state or change their web APIs.

### Prefer captions; stage only bounded audio for asynchronous ASR

Try human-authored subtitles, then platform auto-captions. If neither contains usable speech text, use the extractor to obtain an audio-only stream, not a full video file. Enforce an initial configurable duration limit of 120 minutes and an audio byte limit before ASR. Store audio in a private temporary media adapter (local private storage in development and a private object store in production) and provide the ASR provider a short-lived HTTPS URL. Delete audio as soon as transcription finishes or fails; apply a 48-hour maximum object lifetime for abandoned jobs.

Use Alibaba Cloud DashScope's current `qwen-audio-3.1-asr-flash-filetrans` asynchronous job API for the first provider. Keep it behind an `ASRProvider` interface, reusing the configured DashScope key where possible and adding explicit region/workspace configuration if required. Persist the provider task ID and stage in the job checkpoint; later worker claims poll or resume that task instead of holding a worker lease open while ASR runs. Save timestamped transcript segments to the checkpoint only as long as needed for generation/recovery; the published quiz stores only its cited evidence snapshots. Never log full media URLs, signed URLs, audio, or transcript bodies.

**Alternatives considered:** Synchronous ASR inside one worker call can outlast the existing generation lease and duplicate paid work after a restart. Sending platform media URLs directly to the provider avoids staging, but platform URLs may be short-lived or require site-specific headers; temporary private staging gives the ASR provider a predictable input and supports recovery.

### Keep progress and failure information source-aware

Extend the generation phase contract with real video-resolution and transcription stages, and map them to visible progress labels in the mini program. Persist stage/checkpoint updates before external ASR waits. Distinguish invalid/unsupported links, unavailable/private media, missing speech, ASR configuration/provider failure, timeout, insufficient evidence and quality failure. Retry only transient failures under the existing job budget. A video failure never switches to the search graph.

### Preserve stable request and evidence identity

Canonicalize the extracted platform URL without dropping parameters required by the platform; remove only known analytics parameters. Include the source type, canonical URL and optional learning question in the idempotency digest. Keep source and parser/model versions in the checkpoint so worker recovery cannot silently change the source. On completion, bind opaque evidence IDs to transcript segment IDs, the original public video page and start/end timestamps; reject references not created for the current job.

## Risks / Trade-offs

- [Douyin's undocumented public API or page markup changes] → Keep API-first/page-second parsing isolated from other platforms, monitor categorized failures, preserve fixture coverage, and fail clearly when both public routes refuse access.
- [A URL parser or redirect can access internal services] → Exact host allowlists, HTTP(S)-only URLs, public-address checks on every redirect, strict timeouts and bounded response sizes.
- [ASR provider queue delay or worker restart duplicates work] → Persist provider task IDs and checkpoints, poll on later worker claims, and enforce idempotent submission and the job expiry budget.
- [Audio processing adds cloud cost and sends user-selected media to an external ASR provider] → Tell users in the processing state that audio may be sent for transcription when subtitles are unavailable; enforce per-video duration/byte limits and existing per-user job quotas.
- [Temporary audio or full transcript is retained longer than required] → Use private staging, short-lived signed URLs, cleanup on all terminal paths, a 48-hour lifecycle safety net, and avoid transcript content in logs.
- [Transcription errors or prompt injection affect questions] → Preserve timestamps, use transcript as untrusted evidence, run the existing per-question fact review, and fail when no evidence-backed question passes.
- [First-release ASR account or private object storage is not configured] → Fail closed with a non-retryable configuration status before downloading audio; keep subtitle-only videos usable.

## Migration Plan

1. Add the `VIDEO` source value, source-specific checkpoint fields and migration constraints without changing existing `TOPIC` and `RAG` jobs.
2. Deploy URL classification, video graph and worker support while retaining the old request contract and old routing behavior for ordinary topics and document references.
3. Configure DashScope ASR and private temporary media storage before processing videos without usable subtitles. The VIDEO route has no feature switch; subtitle-backed videos remain usable without ASR/OSS configuration, while no-subtitle jobs fail clearly until these dependencies are ready.
4. Deploy client progress labels and timestamped video evidence rendering. No new route control is required.
5. On rollback, stop creating `VIDEO` jobs and return a clear temporary-unavailable error for recognized supported links; keep existing quiz/evidence snapshots and existing `TOPIC`/`RAG` processing intact. Do not drop source/checkpoint columns or purge already-published quizzes as part of code rollback.

## References

- [LangGraph conditional control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow)
- [yt-dlp supported sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md)
- [Alibaba Cloud Qwen Audio ASR overview](https://help.aliyun.com/zh/model-studio/asr-model)
- [Qwen Audio Filetrans Python SDK](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-filetrans-python-sdk)
- [Qwen Audio Filetrans input limits](https://help.aliyun.com/zh/model-studio/non-realtime-speech-recognition-user-guide)
- [Reference project solution design](https://github.com/Huangbingshuai/free-video-downloader/blob/master/docs/solution-design.md)
- [Reference project implementation summary](https://github.com/Huangbingshuai/free-video-downloader/blob/master/docs/implementation-summary.md)
