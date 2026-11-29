import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { PendingGeneration } from '../src/api/client'
import {
  advanceGenerationProgress, evidenceCaption, evidenceLinkLabel, formatElapsed, generationPhaseLabel, generationPhases, nextPollDelay, optionAppearance, pendingIdentity,
  prunePendingGenerations, selectOption, restartAvailable, topicInputError,
  shouldShowEstimatedProgress, videoEvidenceLink, videoProcessingNotice, webpageFailureCopy,
} from '../src/features/flow'

test('replaces single-choice selections and toggles multiple selections independently', () => {
  assert.deepEqual(selectOption('single', ['a'], 'b'), ['b'])
  assert.deepEqual(selectOption('judge', ['a'], 'b'), ['b'])
  assert.deepEqual(selectOption('multi', ['a'], 'b'), ['a', 'b'])
  assert.deepEqual(selectOption('multi', ['a', 'b'], 'a'), ['b'])
})

test('marks every correct option and highlights a selected distractor after submission', () => {
  assert.equal(optionAppearance('a', ['c'], ['a', 'b']), 'correct')
  assert.equal(optionAppearance('b', ['c'], ['a', 'b']), 'correct')
  assert.equal(optionAppearance('c', ['c'], ['a', 'b']), 'incorrect')
  assert.equal(optionAppearance('d', ['c'], ['a', 'b']), '')
  assert.equal(optionAppearance('c', ['c']), 'selected')
})

test('requires fresh generation with thirty minutes of validity or less', () => {
  const now = Date.parse('2026-11-25T01:00:00Z')
  assert.equal(restartAvailable('2026-11-25T01:30:01Z', now), true)
  assert.equal(restartAvailable('2026-11-25T01:30:00Z', now), false)
  assert.equal(restartAvailable('2026-11-25T00:59:00Z', now), false)
  assert.equal(restartAvailable('not a date', now), false)
})

test('uses the trimmed code point count for the topic limit', () => {
  assert.match(topicInputError('  ') ?? '', /请输入/)
  assert.equal(topicInputError('  ', { hasDocument: true }), undefined)
  assert.match(topicInputError('  ', { hasDocument: false }) ?? '', /请输入/)
  assert.match(topicInputError(' 月 ') ?? '', /2–300/)
  assert.equal(topicInputError('  月相  '), undefined)
  assert.equal(topicInputError('月'.repeat(79) + '🌙'), undefined)
  assert.match(topicInputError('月'.repeat(300) + '🌙') ?? '', /2–300/)
  assert.equal(topicInputError('https://www.bilibili.com/video/BV1xx411c7mD'), undefined)
  assert.equal(topicInputError('https://v.douyin.com/abc/ 学习勾股定理'), undefined)
  assert.equal(topicInputError('https://v.qq.com/x/page/abc.html'), undefined)
  assert.match(topicInputError(`https://bilibili.com/${'a'.repeat(2468)}`) ?? '', /太长/)
})

test('displays the server generation phase and caps polling delay at eight seconds', () => {
  assert.equal(generationPhases.RESOLVING_TOPIC, '理解主题')
  assert.equal(generationPhases.VERIFYING, '核验答案与讲解')
  assert.equal(generationPhaseLabel('FETCHING_WEBPAGE', false), '读取网页链接')
  assert.equal(generationPhaseLabel('EXTRACTING_WEBPAGE', false), '提取网页正文')
  assert.equal(generationPhaseLabel('READING_SOURCES', true), '阅读整份资料并整理考点')
  assert.equal(generationPhaseLabel('READING_SOURCES', false), '查找和核对资料')
  assert.equal(formatElapsed(1000, 0), '0 秒')
  assert.equal(formatElapsed(1000, 66000), '1 分 5 秒')
  assert.deepEqual([2000, 3000, 4500, 6750, 8000].map(nextPollDelay), [3000, 4500, 6750, 8000, 8000])
})

test('webpage generation reports elapsed time without an estimated completion percentage', () => {
  assert.equal(shouldShowEstimatedProgress('WEBPAGE'), false)
  assert.equal(shouldShowEstimatedProgress('VIDEO'), true)
  assert.equal(shouldShowEstimatedProgress(undefined), true)
})

test('generation progress never moves backward when verification returns to repair', () => {
  const verified = advanceGenerationProgress(81, 'GENERATING', 0)
  assert.equal(verified, 81)
  assert.equal(advanceGenerationProgress(verified, 'GENERATING', 30_000), 81)
  assert.equal(advanceGenerationProgress(verified, 'VERIFYING', 25_000), 83)
})

test('whole-document reading progress follows completed planning batches', () => {
  assert.equal(advanceGenerationProgress(22, 'READING_SOURCES', 50_000, null), 22)
  assert.equal(advanceGenerationProgress(22, 'READING_SOURCES', 0, { completedBatches: 2, totalBatches: 4 }), 35)
  assert.equal(advanceGenerationProgress(40, 'READING_SOURCES', 0, { completedBatches: 2, totalBatches: 4 }), 40)
  assert.equal(advanceGenerationProgress(35, 'READING_SOURCES', 0, { completedBatches: 4, totalBatches: 4 }), 48)
})

test('explains transcript extraction and points evidence links at the clip time', () => {
  assert.match(videoProcessingNotice('TRANSCRIBING_AUDIO'), /提取视频口播.*带时间戳/)
  assert.match(videoProcessingNotice('RESOLVING_VIDEO'), /ALAPI.*不会读取你的抖音登录 Cookie/)
  assert.doesNotMatch(videoProcessingNotice('READING_CAPTIONS'), /提交给.*转写/)
  assert.equal(videoEvidenceLink('video_subtitle', 'https://v.douyin.com/abc/', 61.9), 'https://v.douyin.com/abc/?t=61')
  assert.equal(videoEvidenceLink('video_asr', 'https://www.bilibili.com/video/BV1xx?x=1', 12), 'https://www.bilibili.com/video/BV1xx?x=1&t=12')
  assert.equal(videoEvidenceLink('web', 'https://example.com/source', 12), 'https://example.com/source')
})

test('webpage citations show readable excerpts, a page link action and paste alternatives', () => {
  assert.equal(evidenceCaption('webpage', null, '网页正文'), '网页正文 · 原文摘录')
  assert.equal(evidenceLinkLabel('webpage'), '复制网页链接 ↗')
  assert.equal(webpageFailureCopy('WEBPAGE_ACCESS_RESTRICTED')?.title, '网页需要登录或验证')
  assert.match(webpageFailureCopy('WEBPAGE_UNSUPPORTED_CONTENT')?.description ?? '', /粘贴网页正文/)
  assert.match(webpageFailureCopy('WEBPAGE_EVIDENCE_INSUFFICIENT')?.description ?? '', /粘贴网页正文/)
  assert.match(webpageFailureCopy('WEBPAGE_TIMEOUT')?.description ?? '', /重试/)
  assert.match(webpageFailureCopy('WEBPAGE_UNAVAILABLE')?.description ?? '', /重试/)
})

test('drops stale, failed and duplicate pending generations', () => {
  const now = Date.parse('2026-11-25T08:00:00Z')
  const entry = (
    key: string,
    input: PendingGeneration['input'],
    requestedAt: number,
    status?: PendingGeneration['status'],
  ): PendingGeneration => ({ kind: 'generate', input, title: key, key, requestedAt, status })
  const entries = [
    entry('stale', { topic: '四季成因' }, now - 25 * 60 * 60 * 1000),
    entry('old', { topic: 'Vibe Coding' }, now - 1000),
    entry('new', { topic: '  VIBE   coding ' }, now - 500),
    entry('failed', { topic: '月相' }, now, 'FAILED'),
    entry('keyed', { topicKey: 'seasons' }, now - 2000),
    entry('fresh', { topic: '量子纠缠' }, now - 2000),
  ]

  assert.deepEqual(prunePendingGenerations(entries, now).map((item) => item.key), ['new', 'keyed', 'fresh'])
  assert.equal(pendingIdentity(entries[1]), 'topic:vibe coding')
  assert.equal(pendingIdentity(entries[4]), 'key:seasons')
})
