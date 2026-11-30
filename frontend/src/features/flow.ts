import type { PendingGeneration } from '../api/client'

export const FIRST_POLL_DELAY = 2000
export const RESTART_CUTOFF_MS = 30 * 60 * 1000
export const PENDING_AGE = 24 * 60 * 60 * 1000
export const PENDING_UNSUBMITTED_AGE = 10 * 60 * 1000

export function pendingIdentity(entry: PendingGeneration): string {
  return 'topicKey' in entry.input
    ? `key:${entry.input.topicKey}`
    : `topic:${entry.input.topic.trim().replace(/\s+/g, ' ').toLowerCase()}`
}

export function prunePendingGenerations(entries: PendingGeneration[], now = Date.now()): PendingGeneration[] {
  const seen = new Set<string>()
  return entries
    .filter((entry) => entry.requestedAt > now - PENDING_AGE && entry.status !== 'FAILED' && entry.status !== 'REJECTED')
    .sort((left, right) => right.requestedAt - left.requestedAt)
    .filter((entry) => {
      const identity = pendingIdentity(entry)
      if (seen.has(identity)) return false
      seen.add(identity)
      return true
    })
}

export type QuizRejectionFailure = {
  title: string
  description: string
  retry: 'none'
  requestId?: string | null
}

export function quizRejectionFailure(
  reason: string,
  requestId?: string | null,
): QuizRejectionFailure | undefined {
  const copy: Record<string, Pick<QuizRejectionFailure, 'title' | 'description'>> = {
    NON_LEARNING: {
      title: '这段内容暂时无法出题',
      description: '请输入一个学习主题或具体问题，再重新生成。',
    },
    MALICIOUS_INSTRUCTION: {
      title: '无法围绕该请求出题',
      description: '可以改为学习安全防护、风险识别或信息保护。',
    },
    UNLAWFUL_PURPOSE: {
      title: '无法围绕该目的出题',
      description: '可以改为了解相关法律、风险或预防措施。',
    },
    VULGAR_EXPLICIT: {
      title: '无法围绕该内容出题',
      description: '请改为健康、正当的学习主题。',
    },
    AMBIGUOUS: {
      title: '还需要一个学习主题',
      description: '请补充你想学习的主题或具体问题，再重新生成。',
    },
  }
  const rejection = copy[reason]
  return rejection ? { ...rejection, retry: 'none', requestId } : undefined
}

export const questionTypeLabels = { single: '单选题', multi: '多选题', judge: '判断题' }

export function selectOption(type: keyof typeof questionTypeLabels, selected: string[], optionId: string): string[] {
  if (type !== 'multi') return [optionId]
  return selected.includes(optionId) ? selected.filter((id) => id !== optionId) : [...selected, optionId]
}

export function optionAppearance(optionId: string, selected: string[], correct?: string[]) {
  if (correct?.includes(optionId)) return 'correct'
  if (selected.includes(optionId)) return correct ? 'incorrect' : 'selected'
  return ''
}

export function restartAvailable(expiresAt: string, now = Date.now()): boolean {
  return Date.parse(expiresAt) - now > RESTART_CUTOFF_MS
}

export function topicLength(input: string): number {
  return Array.from(input.trim()).length
}

export const MAX_TOPIC_LENGTH = 300
const MAX_VIDEO_INPUT_LENGTH = 2048 + MAX_TOPIC_LENGTH + 120

export function topicInputError(input: string, options: { hasDocument?: boolean } = {}): string | undefined {
  const videoUrl = /https?:\/\/[^\s<>"']+/i.test(input.trim())
  if (videoUrl) return Array.from(input.trim()).length > MAX_VIDEO_INPUT_LENGTH ? '视频链接或附加内容太长，请使用平台分享链接并将学习问题控制在 300 字以内。' : undefined
  const length = topicLength(input)
  if (length === 0) return options.hasDocument ? undefined : '请输入想学的主题，或在下方选一个。'
  if (length < 2 || length > MAX_TOPIC_LENGTH) return '主题需要 2–300 字，请调整后再试。'
}

export const generationPhases = {
  NO_QUIZ_ASSESSMENT: '理解学习请求',
  RESOLVING_TOPIC: '拆解主题与考点',
  READING_SOURCES: '搜索并核验资料',
  RESOLVING_VIDEO: '识别并解析视频链接',
  READING_CAPTIONS: '读取字幕并整理视频内容',
  TRANSCRIBING_AUDIO: '转写视频音轨',
  FETCHING_WEBPAGE: '读取网页链接',
  EXTRACTING_WEBPAGE: '提取网页正文',
  GENERATING: '组织题目与选项',
  VERIFYING: '核对答案和解析',
  REPAIRING: '根据核验结果修正题目',
  PREPARING_ILLUSTRATIONS: '挑选并生成题目配图',
  FINALIZING: '整理题组并准备打开',
} as const

export function generationPhaseLabel(
  phase: keyof typeof generationPhases | null | undefined,
  wholeDocument: boolean,
): string | undefined {
  if (!phase) return undefined
  if (wholeDocument && phase === 'READING_SOURCES') return '阅读整份资料并整理考点'
  return generationPhases[phase]
}

export function videoProcessingNotice(phase: keyof typeof generationPhases | null | undefined): string {
  if (phase === 'RESOLVING_VIDEO') {
    return '抖音分享链接和视频内容会提交给已配置的 ALAPI 服务处理；不会读取你的抖音登录 Cookie。'
  }
  return phase === 'TRANSCRIBING_AUDIO'
    ? '正在提取视频口播并整理带时间戳的转写内容。'
    : '视频内容只用于生成练习，题目依据会标出视频片段时间。'
}

export function webpageFailureCopy(code: string): { title: string; description: string } | undefined {
  const paste = '可以粘贴网页正文后再生成。'
  const messages: Record<string, { title: string; description: string }> = {
    WEBPAGE_INVALID_LINK: { title: '网页链接无效', description: `请检查链接是否完整，并确认它是公开的 HTTP 或 HTTPS 网页。${paste}` },
    WEBPAGE_MULTIPLE_LINKS: { title: '一次只能学习一个网页', description: `请保留一个网页链接后重试。${paste}` },
    WEBPAGE_REDIRECT_LIMIT: { title: '网页跳转次数过多', description: `当前链接经过过多跳转，无法安全读取。${paste}` },
    WEBPAGE_ACCESS_RESTRICTED: { title: '网页需要登录或验证', description: `当前无法读取受登录或验证保护的页面。${paste}` },
    WEBPAGE_UNSUPPORTED_CONTENT: { title: '链接不是可读取的网页', description: `目前只支持公开的 HTML 网页内容。${paste}` },
    WEBPAGE_TOO_LARGE: { title: '网页内容超出读取上限', description: `请复制需要学习的正文，粘贴后再生成。` },
    WEBPAGE_CONTENT_UNAVAILABLE: { title: '没有读取到足够的网页正文', description: `页面可能没有可提取的正文，或内容不足以出题。${paste}` },
    WEBPAGE_EVIDENCE_INSUFFICIENT: { title: '网页内容依据不足', description: `页面正文暂时支撑不了可靠题目。${paste}` },
    WEBPAGE_INVALID_EVIDENCE: { title: '网页引用校验失败', description: `当前页面内容无法确认来源，请重新生成或粘贴正文。` },
    WEBPAGE_QUALITY_FAILED: { title: '网页题目没有通过核验', description: `页面内容暂时无法生成合格题目，请稍后重试或粘贴正文。` },
    WEBPAGE_TIMEOUT: { title: '读取网页超时', description: '网页读取暂时超时，可以重试，或粘贴正文后再生成。' },
    WEBPAGE_UNAVAILABLE: { title: '暂时无法读取该网页', description: '请稍后重试，或粘贴网页正文后再生成。' },
  }
  return messages[code]
}

export function evidenceCaption(sourceType: string, location?: string | null, organization?: string | null): string {
  if (sourceType === 'webpage') return '网页正文 · 原文摘录'
  if (sourceType === 'video_subtitle' || sourceType === 'video_asr') {
    return `${sourceType === 'video_asr' ? '视频转写' : '视频字幕'} · ${location ?? '片段位置未知'}`
  }
  return location ? `资料位置 · ${location}` : `来源 · ${organization ?? ''}`
}

export function evidenceLinkLabel(sourceType: string): string {
  if (sourceType === 'webpage') return '复制网页链接 ↗'
  if (sourceType === 'video_subtitle' || sourceType === 'video_asr') return '复制视频片段链接 ↗'
  return '复制出处链接 ↗'
}

export function videoEvidenceLink(sourceType: string, url: string, startTime?: number | null): string {
  const videoEvidence = sourceType === 'video_subtitle' || sourceType === 'video_asr'
  return videoEvidence && startTime != null
    ? `${url}${url.includes('?') ? '&' : '?'}t=${Math.floor(startTime)}`
    : url
}

const generationProgressRanges: Record<keyof typeof generationPhases, [number, number]> = {
  NO_QUIZ_ASSESSMENT: [2, 10],
  RESOLVING_TOPIC: [10, 20],
  READING_SOURCES: [22, 40],
  RESOLVING_VIDEO: [6, 20],
  READING_CAPTIONS: [22, 40],
  TRANSCRIBING_AUDIO: [22, 42],
  FETCHING_WEBPAGE: [6, 20],
  EXTRACTING_WEBPAGE: [22, 40],
  GENERATING: [45, 68],
  VERIFYING: [70, 80],
  REPAIRING: [82, 88],
  PREPARING_ILLUSTRATIONS: [90, 98],
  FINALIZING: [99, 99],
}

function generationProgressInterval(phase: keyof typeof generationPhases | null | undefined): number {
  return phase === 'PREPARING_ILLUSTRATIONS' ? 10_000 : 2500
}

export function generationProgressPercent(phase: keyof typeof generationPhases | null | undefined, elapsedMs: number): number {
  const [start, end] = phase ? generationProgressRanges[phase] : [2, 5]
  return Math.min(end, start + Math.floor(Math.max(0, elapsedMs) / generationProgressInterval(phase)))
}

export type CoverageProgress = { completedBatches: number; totalBatches: number }

function coveredBatchPercent(progress?: CoverageProgress | null): number | undefined {
  if (!progress || progress.totalBatches <= 0 || progress.completedBatches < 0) return undefined
  return Math.max(22, Math.min(48, 22 + Math.floor(26 * progress.completedBatches / progress.totalBatches)))
}

export function advanceGenerationProgress(
  previousPercent: number,
  phase: keyof typeof generationPhases | null | undefined,
  elapsedMs: number,
  coverageProgress?: CoverageProgress | null,
): number {
  const percent = phase === 'READING_SOURCES' && coverageProgress === null ? 22
    : phase === 'READING_SOURCES' ? coveredBatchPercent(coverageProgress) : undefined
  const [start, end] = phase ? generationProgressRanges[phase] : [2, 5]
  const phasePercent = percent ?? generationProgressPercent(phase, elapsedMs)
  const phaseWasAlreadyPassed = previousPercent >= end
  const interval = generationProgressInterval(phase)
  const extensionThreshold = Math.max(0, end - start) * interval
  const extensionElapsed = phaseWasAlreadyPassed ? elapsedMs : Math.max(0, elapsedMs - extensionThreshold)
  const extensionBase = phaseWasAlreadyPassed ? previousPercent : end
  const gradualExtension = extensionElapsed > 0
    ? Math.min(99, extensionBase + Math.floor(extensionElapsed / 8000))
    : phasePercent
  return Math.max(previousPercent, phasePercent, gradualExtension)
}

export function formatElapsed(startedAt: number, now = Date.now()): string {
  const seconds = Math.max(0, Math.floor((now - startedAt) / 1000))
  const minutes = Math.floor(seconds / 60)
  return minutes ? `${minutes} 分 ${seconds % 60} 秒` : `${seconds} 秒`
}

export function nextPollDelay(delay: number): number {
  return Math.min(Math.round(delay * 1.5), 8000)
}

export function formatCompletionDate(timestamp: string): string {
  const date = new Date(timestamp)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日 ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function formatDateDivider(timestamp?: string | null): string {
  if (!timestamp) return '创建时间未知'
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return '创建时间未知'
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())}`
}

export function formatTimeOnly(timestamp?: string | null): string {
  if (!timestamp) return '--:--:--'
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return '--:--:--'
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

export function makeKey(): string {
  // A collision-resistant request identifier, never an authentication credential.
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`
}
