# Design

## Context

See `proposal.md` for motivation and `specs/question-illustrations/spec.md` for observable requirements. The four source workflows call the same worker publish boundary after producing a validated quiz. Quiz content is stored as JSON, and answer receipts plus completed records preserve projected question snapshots. The existing video worker uses a private OSS bucket and short-lived signed GET URLs.

Official Alibaba Cloud documentation was checked on 2026-11-29:

- [Qwen Image 3.0 model information](https://help.aliyun.com/zh/model-studio/qwen-image-3-0) lists text-to-image output, standard `qwen-image-3.0`, and a current listed price of RMB 0.18/image.
- [Image generation API reference](https://help.aliyun.com/zh/model-studio/qwen-image-generation-and-editing-api-reference), updated 2026-11-20, documents DashScope synchronous and asynchronous generation. Async is recommended for batch scenarios; returned task and source image URLs are temporary (up to 24 hours), so the generated image must be copied to durable storage.
- [OSS signed URL download documentation](https://help.aliyun.com/zh/oss/developer-reference/download-an-object-using-a-signed-url-generated-with-oss-sdk-for-python-v2) documents private object reads through time-limited signed GET URLs.

## Goals / Non-Goals

**Goals:**

- Add an optional image enrichment stage without changing source routing, quiz validation, evidence, answers, or minimum publish rules.
- Keep object access private and make image display work for both current attempts and durable answer/history snapshots.
- Limit added latency and provider load through parallel requests with bounded concurrency and explicit quotas.

**Non-Goals:**

- Image-based questions, OCR, image-based answer evaluation, or replacing textual evidence and explanations.
- Generating multiple illustrations per question, editing user-uploaded images, or adding an image library UI.
- Backfilling old quizzes or changing existing source workflow contracts.

## Decisions

### Enrich validated questions at the shared publish boundary

Run optional image enrichment only after a source graph returns a quiz that has already passed its existing validation. The common worker boundary serves TOPIC, RAG, VIDEO, and WEBPAGE, so routing and source-specific generation remain untouched. The enrichment layer receives the validated quiz and returns the same quiz with optional illustration metadata on eligible questions. It must not mutate stem, options, answer, explanation, evidence, takeaways, or question count. If enhancement setup fails, publication proceeds with the original quiz.

Alternatives considered: adding image generation separately to all four source graphs duplicates behavior and risks route drift; generating during candidate creation can consume resources on questions later rejected by quality checks.

### Select eligible questions first, failing closed

Use a separate, structured selection step over the final validated question set to return eligible question IDs and a concise visual brief. Require clear learning value such as spatial structure, process, or comparison; cap the result to one image per question and a configurable share of questions (50% by default, with a one-image minimum for small quizzes). If selection is malformed, unavailable, or does not clearly justify an image, select no image. Generate clean educational illustrations without embedded labels or answer-revealing annotations; the text remains authoritative.

Alternatives considered: generate for every question (unnecessary cost and clutter); infer from topic keywords alone (misses context and can select irrelevant diagrams); use a separate hand-maintained topic taxonomy (high maintenance and poor coverage).

### Use DashScope async Qwen Image 3.0 with bounded parallel work

Use the native DashScope asynchronous image-generation API with configurable model default `qwen-image-3.0`. Submit eligible questions concurrently under a small configurable semaphore and a shared provider rate/budget limit; poll each task with bounded backoff and a maximum deadline. Download each result immediately because the provider URL expires within 24 hours. A task error, timeout, limit, invalid image, or exhausted budget only omits that question's image. Do not retry image generation in a way that can block quiz delivery.

Alternatives considered: synchronous image calls serialize work and hold worker requests longer; the OpenAI-compatible endpoint does not expose the full asynchronous feature set described by the provider docs; unconstrained concurrency risks account throttling and worker saturation. The published 0.18 RMB/image is the current listed standard-model price and is not a billing guarantee.

### Store private OSS object keys, never temporary provider or signed URLs

Copy validated image bytes to the existing private OSS storage pattern, using a non-guessable key scoped by quiz/question and no user-provided text. Reuse the configured OSS account/bucket integration where deployment settings permit; keep image-specific bucket/endpoint configuration separate if the existing video-specific settings cannot safely serve both. Set private ACL, content type, and bounded object size. Persist only stable object key and media metadata in the question JSON. At each authorized question/receipt/history projection, create a short-lived signed GET URL; never store that URL in the quiz or receipt snapshot. Sign only after resource ownership has been established. On upload or URL-signing failure, omit the image field from that response and continue.

Alternatives considered: public OSS URLs violate private-bucket access; storing signed URLs makes history expire; proxying every image byte through FastAPI adds bandwidth and latency.

### Extend question snapshots additively and keep rendering optional

Add optional illustration metadata to the projected question contract. The quiz JSON, first answer receipt, completed record answers, and saved question snapshots retain the stable object reference so replay and mistake practice resolve the same image. Old records without metadata remain valid. The API resolves object references to signed URLs only for authorized reads. In Taro/React, render an image below the stem and before options in the approved prototype style; maintain a local load-error state that removes the image region without affecting answer interaction.

Alternatives considered: persist a URL in the receipt (expires and leaks a time-bound credential); use a separate history lookup by question ID (can resolve a changed image and does not preserve the original snapshot).

### Keep image safety separate from question validity

Apply existing content-safety policy to the visual brief and generated asset before upload. Reject assets with unsafe content, unexpected MIME type, excessive dimensions/size, or invalid decoding; rejection removes only the image. Log per-job aggregate counts and failure categories without logging signed URLs, credentials, or full image bytes.

## Risks / Trade-offs

- [Image tasks increase worker occupancy and quiz latency] → Bound per-job and process-wide concurrency, enforce an overall enrichment deadline/budget, and publish text-only quizzes when the deadline is reached.
- [Provider URL may expire before it is copied] → Download each completed result immediately; do not defer OSS upload until after all tasks finish.
- [Generated diagrams may include incorrect labels or imply a wrong answer] → Request unlabeled explanatory art, retain text as the authority, apply image safety checks, and omit questionable output.
- [A signed URL can expire while a page remains open] → Use a reasonable short TTL and resolve a fresh URL when the API is called again; hide failed loads.
- [Shared video OSS settings may not match image deployment needs] → Use isolated illustration storage settings; keep referenced objects private for at least as long as answer/history snapshots remain available.
- [A worker can upload an object before a database commit fails] → Use deterministic object keys so retries overwrite rather than duplicate; do not apply automatic age-based deletion while historical records can still reference images. A future reference-aware sweep can reclaim unreferenced objects.
- [Image generation creates variable cost] → Keep eligibility selective and enforce configurable per-job/provider budgets; current provider pricing may change.

## Migration Plan

1. Deploy additive optional question metadata and API projection that tolerates missing illustration fields.
2. Deploy worker image settings and configure provider credentials, private OSS write/read signing, timeout, and budget limits. Once required service credentials and storage settings are present, the optional per-question enrichment runs automatically.
3. Deploy the approved client rendering behavior together with the configured worker.
4. Roll back the application version if needed. Keep any object referenced by quiz or history snapshots private and available; existing quiz and record JSON requires no migration. Do not configure age-based lifecycle deletion until an image-reference retention policy exists.

## Open Questions

None that change this approach. Exact concurrency, rate, deadline, URL TTL, image dimensions, and object lifecycle values are deployment configuration choices to set from measured provider latency and service quotas during implementation.
