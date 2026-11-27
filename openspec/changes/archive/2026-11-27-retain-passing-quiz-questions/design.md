# Design

## Context

See proposal.md for motivation and specs/quiz-generation-quality/spec.md for the 12-question target, 6-question publication minimum, and question-level regression diagnostics. The current graph validates a 12-question draft as one object; its review result also becomes all-or-nothing. The domain schema and generation publication path assume at least 12 questions, while attempt and record APIs already derive totals from the stored question list. Terminal jobs clear their workflow checkpoint, so review details must be kept separately if real-run diagnostics are to survive completion.

## Goals / Non-Goals

**Goals:**

- Keep every question that passed review unchanged while repairing or replacing only failed questions.
- Prefer a complete 12-question practice set, but safely publish 6–11 passed questions when budget or evidence prevents completion.
- Preserve enough bounded diagnostic data to explain which question and option failed review during a real provider-backed run.
- Continue using the existing generation graph, evidence rules, attempt flow, and model-call budget.

**Non-Goals:**

- Publishing a question or option that remains unsupported, ambiguous, or inconsistent with its evidence.
- Changing the evidence standard, search provider, or model routing policy.
- Exposing internal review diagnostics or answer keys through ordinary user-facing APIs.
- Requiring a partial set to contain every question type; the 12-question target retains the existing type coverage rule.

## Decisions

### 1. Treat question review outcomes independently

Change review evaluation to return passed questions and failed-question findings separately instead of returning `quiz=None` for any issue. A finding identifies the affected question and, where applicable, the option, the verdict (`unknown`, `supported`, or `excluded`), the issue code, reviewer reason, and evidence references. Question-level defects such as ambiguity or duplication have no option identifier.

After an initial review, freeze passed questions: later repair calls must not rewrite their stems, options, answers, explanations, or citations. Repair only the failed question slots. When a failed option is merely unknown, use a reviewer search query for bounded supplemental retrieval when available; if it remains unverified, replace that question rather than turning absence of evidence into a wrong answer. Newly repaired or replaced questions go through structure validation and the same evidence review before they can join the passed set.

The graph continues to target 12 questions and uses its existing bounded repair/search budget. Each repair pass uses the remaining budget; it does not restart a full 12-question generation. Candidate IDs remain unique, with replacement questions assigned to the failed slots. If replacements cannot reach 12 but produce at least 6 accepted questions, publish only those accepted questions. If fewer than 6 pass, keep the existing quality-failure path.

### 2. Separate draft validation from publishable-set validation

Keep the model's initial draft target at 12 and retain per-question schema rules, including option structure, correct-answer cardinality, citations, and the multi-choice distractor requirement. Add a publication validation path that accepts 6–12 reviewed questions. A 12-question set must still include single-choice, multiple-choice, and judge questions; a 6–11 question set may omit one or more types, as requested. Do not globally relax unrelated fixed-question or legacy validation paths.

The persisted quiz is the accepted subset only. Existing attempt and record code already calculates `totalQuestions` from the stored list, so preserve that snapshot behavior and confirm all progress, completion, score, and history views use the actual count. Replace the loading copy that promises “12 questions” with neutral wording; the normal progress meter will show the actual total without a separate partial-set warning.

### 3. Preserve bounded review diagnostics outside the cleared checkpoint

Store review findings on the generation job in a dedicated internal JSON field, separate from the resumable graph checkpoint. Append each review round's blocked question/option, bounded text snapshot, issue code, reviewer reason, evidence IDs, and disposition (retained, repaired, replaced, or rejected). Do not store raw source passages, secrets, or full prompts. Keep the field out of public API responses and apply the existing generation-job cleanup lifecycle so the diagnostic data expires with its job.

The provider-backed smoke/regression runner reads that internal job diagnostic after completion and writes a JSON test artifact containing the job ID, topic, model/search call summary, final question count/status, and per-question/per-option findings. The artifact is for a controlled public-topic test and contains no credentials or raw source text. This makes a real failure actionable without broadening user access to internal model review data.

### 4. Keep failure handling scoped

If the topic cannot be grounded, global takeaways fail evidence validation, the work budget is exhausted before six questions pass, or the task expires, the job still fails as a whole. Those conditions cannot be attributed to one replaceable question. A question-local defect must never discard already accepted questions when the minimum set can still be formed.

## Risks / Trade-offs

- [Risk] Merging repaired questions can introduce duplicate IDs, repeated stems, or broken question ordering → Re-run set-level structural validation after each replacement and before publication; retain passing question IDs and fill failed slots deterministically.
- [Risk] Partial sets may not include all three question types → This is allowed only for 6–11 question sets; preserve every individual question's own type constraints and show the actual total in normal progress UI.
- [Risk] Review snapshots can contain user-derived question text → Store only failed findings, keep them internal, omit raw materials, and expire them with the generation job.
- [Risk] More targeted repair or replacement can consume extra model/search calls → Reuse existing checkpoints and budgets, stop at the configured limit, and publish only if at least six questions pass.

## Migration Plan

1. Add the nullable diagnostic field and migration; old rows without it remain readable.
2. Deploy question-level outcomes, bounded replacement, and 6–12 publication validation while retaining the 12-question generation target.
3. Update user progress copy and the provider-backed regression runner; run a real provider-backed topic and inspect its structured artifact before considering rollout complete.
4. Roll back by disabling partial publication and reverting the code; leave the nullable diagnostic field in place until a later safe schema migration. Previously published quiz snapshots remain unchanged.
