import { Text, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useEffect, useRef, useState } from 'react'
import { api, type PendingGeneration } from '../api/client'
import { attemptNeedsRegeneration, messageForError, RequestError } from '../api/request'
import type { Attempt, GenerationJob, QuizGroup } from '../api/types'
import { Action, Tape } from '../components/comic'
import { advanceGenerationProgress, FIRST_POLL_DELAY, formatElapsed, generationPhaseLabel, nextPollDelay, quizRejectionFailure, videoProcessingNotice, webpageFailureCopy } from './flow'

export type GenerationIntent =
  | PendingGeneration
  | { kind: 'saved'; topicKey: string; title: string; key: string }

type Failure = {
  title: string
  description: string
  retry: 'same' | 'new' | 'none'
  requestId?: string | null
}

function jobFailure(job: GenerationJob): Failure {
  const issue = job.error
  const retry = issue?.retryable ? 'new' : 'none'
  const rejection = issue && quizRejectionFailure(issue.code, issue.requestId)
  if (rejection) return rejection
  if (job.source === 'WEBPAGE' && issue) {
    const copy = webpageFailureCopy(issue.code)
    if (copy) return { ...copy, retry, requestId: issue.requestId }
  }
  if (job.source === 'VIDEO' && issue) {
    const titles: Record<string, string> = {
      VIDEO_INVALID_LINK: '视频链接无效',
      VIDEO_PLATFORM_UNSUPPORTED: '暂不支持这个视频平台',
      VIDEO_UNAVAILABLE: '当前无法读取这个视频',
      VIDEO_PARSER_CONFIGURATION: 'ALAPI Token、接口权限或可用额度不足',
      VIDEO_PARSER_UNAVAILABLE: 'ALAPI 视频内容提取暂不可用',
      VIDEO_TOO_LONG: '视频时长超出处理上限',
      VIDEO_AUDIO_TOO_LARGE: '视频音轨超出处理上限',
      VIDEO_ASR_CONFIGURATION: '音轨转写尚未配置',
      VIDEO_ASR_PROVIDER_FAILED: '音轨转写失败',
      VIDEO_ASR_PENDING: '音轨正在转写',
      VIDEO_NO_SPEECH: '视频里没有可用语音内容',
      VIDEO_AUDIO_UNAVAILABLE: '当前无法提取视频音轨',
      VIDEO_TRANSCRIPT_TOO_LARGE: '视频转写内容过长',
      VIDEO_EVIDENCE_INSUFFICIENT: '视频内容依据不足',
      VIDEO_QUALITY_FAILED: '视频题目没有通过核验',
    }
    return { title: titles[issue.code] || '视频题目暂时没生成', description: issue.message, retry, requestId: issue.requestId }
  }
  if (issue?.code === 'QUIZ_EXPIRED') {
    return { title: '这组练习已到期', description: issue.message, retry, requestId: issue.requestId }
  }
  if (issue?.code === 'SOURCE_INSUFFICIENT') {
    return { title: '这个主题的依据不足', description: '找到的资料还支撑不了足够多的有依据题目。可以缩小范围或换个主题。', retry, requestId: issue.requestId }
  }
  if (issue?.code === 'RAG_EVIDENCE_INSUFFICIENT') {
    return { title: '所选资料和问题关联不足', description: issue.message, retry: 'new', requestId: issue.requestId }
  }
  if (issue?.code === 'TOPIC_NEEDS_CLARIFICATION') {
    return { title: '想了解哪一部分？', description: issue.message, retry, requestId: issue.requestId }
  }
  if (issue?.code === 'SEARCH_UNAVAILABLE') {
    return { title: '资料检索暂时不可用', description: issue.message, retry, requestId: issue.requestId }
  }
  if (issue?.code === 'GENERATION_QUALITY_FAILED') {
    return { title: '这组题没有通过核验', description: '这组题暂时无法用于练习。你可以重新生成，或换个主题。', retry, requestId: issue.requestId }
  }
  return {
    title: '题目暂时没生成',
    description: issue?.message || '请稍后再试，或从首页选择另外一个主题。',
    retry,
    requestId: issue?.requestId,
  }
}

export function GenerationScreen({ intent, visible, inline = false, onCancel, onOpen, onInvalidTopic, onStartAgain, onJobId, onFailed }: {
  intent: GenerationIntent
  visible: boolean
  inline?: boolean
  onCancel: (finished: boolean) => void
  onOpen: (attempt: Attempt) => void
  onInvalidTopic: (message: string) => void
  onStartAgain: () => void
  onJobId: (id: string) => void
  onFailed: (message?: string) => void
}) {
  const [failure, setFailure] = useState<Failure>()
  const [status, setStatus] = useState<GenerationJob>()
  const [now, setNow] = useState(Date.now)
  const [connecting, setConnecting] = useState(false)
  const [retryTrigger, setRetryTrigger] = useState(0)
  const job = useRef<GenerationJob>()
  const jobId = useRef(intent.kind === 'generate' ? intent.jobId : undefined)
  const intentIdentity = intent.kind === 'generate'
    ? `${intent.key}:${JSON.stringify(intent.input)}:${intent.jobId ?? ''}`
    : `${intent.key}:${intent.topicKey}`
  const progressIdentity = intent.kind === 'generate'
    ? `${intent.key}:${JSON.stringify(intent.input)}`
    : `${intent.key}:${intent.topicKey}`
  const generationProgress = useRef<{
    identity: string
    phase: GenerationJob['phase']
    phaseStartedAt: number
    phaseStartPercent: number
    percent: number
  }>({ identity: progressIdentity, phase: undefined, phaseStartedAt: Date.now(), phaseStartPercent: 0, percent: 0 })
  if (generationProgress.current.identity !== progressIdentity) {
    generationProgress.current = {
      identity: progressIdentity,
      phase: undefined,
      phaseStartedAt: now,
      phaseStartPercent: 0,
      percent: 0,
    }
  }
  const group = useRef<QuizGroup>()
  const attemptKey = `${intent.key}-attempt`
  const callbacks = useRef({ onOpen, onInvalidTopic, onJobId, onFailed })
  callbacks.current = { onOpen, onInvalidTopic, onJobId, onFailed }

  useEffect(() => {
    if (!visible || failure || intent.kind !== 'generate') return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [failure, intent.kind, visible])

  useEffect(() => {
    if (!visible || failure) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined

    async function run(delay: number) {
      try {
        if (!group.current) {
          if (intent.kind === 'saved') group.current = await api.savedQuiz(intent.topicKey)
          else {
            let result = job.current
            if (!result || result.status === 'QUEUED' || result.status === 'RUNNING') {
              result = jobId.current
                ? await api.job(jobId.current)
                : await api.generate(intent.input, intent.key)
            }
            if (!active) return
            if (!jobId.current) {
              jobId.current = result.jobId
              callbacks.current.onJobId(result.jobId)
            }
            job.current = result
            setStatus(result)
            setConnecting(false)
            if (result.status === 'FAILED' || result.status === 'REJECTED') {
              const failed = jobFailure(result)
              callbacks.current.onFailed(failed.description)
              setFailure(failed)
              return
            }
            if (result.status !== 'SUCCEEDED') {
              timer = setTimeout(() => { void run(nextPollDelay(delay)) }, delay)
              return
            }
            if (!result.quizId || !result.quizExpiresAt) {
              throw new RequestError('MISSING_QUIZ', '练习暂时无法打开，请重新生成。', 0)
            }
            group.current = { quizId: result.quizId, quizExpiresAt: result.quizExpiresAt }
          }
        }

        if (!active) return
        const attempt = await api.startAttempt(group.current.quizId, attemptKey)
        if (active) callbacks.current.onOpen(attempt)
      } catch (problem) {
        if (!active) return
        const requestError = problem instanceof RequestError ? problem : undefined
        if (!group.current && !jobId.current && requestError?.status === 409) {
          const current = await api.currentJob().catch(() => null)
          if (!active) return
          if (current) {
            jobId.current = current.jobId
            job.current = current
            callbacks.current.onJobId(current.jobId)
            setStatus(current)
            setConnecting(false)
            timer = setTimeout(() => { void run(FIRST_POLL_DELAY) }, 0)
            return
          }
        }
        if (!group.current && jobId.current && requestError?.retryable) {
          setConnecting(true)
          timer = setTimeout(() => { void run(nextPollDelay(delay)) }, delay)
          return
        }
        if (requestError?.code === 'INVALID_INPUT') {
          callbacks.current.onInvalidTopic(messageForError(problem))
          return
        }
        const unavailable = group.current && attemptNeedsRegeneration(problem)
        const insufficient = requestError?.code === 'SOURCE_INSUFFICIENT'
        const reportedToHome = unavailable || insufficient || requestError?.code === 'MISSING_QUIZ'
          || requestError?.status === 404 || (requestError && !requestError.retryable)
        if (reportedToHome) {
          callbacks.current.onFailed(messageForError(problem))
        } else {
          Taro.showToast({ title: '题目生成遇到问题', icon: 'none', duration: 3000 })
        }
        setFailure({
          title: unavailable ? '这组练习已不可用' : insufficient ? '这个主题的依据不足' : '题目暂时没准备好',
          description: unavailable ? '可以重新生成一组练习。' : messageForError(problem),
          retry: unavailable || requestError?.code === 'MISSING_QUIZ' || requestError?.status === 404 ? 'new'
            : (requestError?.retryable || !requestError ? 'same' : 'none'),
          requestId: requestError?.requestId,
        })
      }
    }

    void run(FIRST_POLL_DELAY)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [attemptKey, failure, intentIdentity, retryTrigger, visible])

  const live = intent.kind === 'generate'
  const wholeDocument = Boolean(live && (
    status?.studyScope === 'WHOLE_DOCUMENT'
    || (intent.input.source === 'RAG' && !intent.input.topic.trim())
  ))
  const videoSource = status?.source === 'VIDEO'
  const title = live ? status?.topicTitle || intent.title : intent.title
  const createdAt = status?.createdAt ? Date.parse(status.createdAt) : NaN
  const startedAt = Number.isFinite(createdAt) ? createdAt : live ? intent.requestedAt : now
  const phase = status?.status === 'SUCCEEDED' ? '正在打开练习'
    : status?.phase ? generationPhaseLabel(status.phase, wholeDocument)
      : status?.status === 'QUEUED' ? '排队中'
        : status ? '准备开始处理' : jobId.current ? '读取出题进度' : '正在提交主题'
  if (generationProgress.current.phase !== status?.phase) {
    generationProgress.current.phase = status?.phase
    generationProgress.current.phaseStartedAt = now
    generationProgress.current.phaseStartPercent = generationProgress.current.percent
  }
  const elapsedMs = Math.max(0, now - generationProgress.current.phaseStartedAt)
  const percent = status?.status === 'SUCCEEDED' ? 100
    : advanceGenerationProgress(
      generationProgress.current.phaseStartPercent,
      status?.phase,
      elapsedMs,
      wholeDocument ? status?.coverageProgress ?? null : undefined,
    )
  generationProgress.current.percent = percent

  if (inline) {
    if (status?.status === 'SUCCEEDED') return null
    if (failure) return <View className='generation-inline-error'>
      <View className='generation-inline-copy'>
        <Text className='field-error'>{failure.title}</Text>
        <Text className='generation-inline-description'>{failure.description}</Text>
      </View>
      <Action onClick={failure.retry === 'new' ? onStartAgain : () => onCancel(true)}>
        {failure.retry === 'new' ? '重新生成' : '修改输入'}
      </Action>
    </View>
    return <View className='generation-inline' aria-label='题目生成进度'>
      <View className='generation-inline-meta'>
        <Text className='generation-inline-phase'>{connecting ? '重新连接中' : phase}</Text>
        <View className='generation-inline-reading'>
          <Text className='generation-inline-time'>已用 {formatElapsed(startedAt, now)}</Text>
          <Text className='generation-inline-percent'>{percent}%</Text>
        </View>
      </View>
      <View
        className='generation-progress-track'
        role='progressbar'
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-label='题目生成进度'
      >
        <View className='generation-progress-fill' style={{ width: `${percent}%` }} />
      </View>
    </View>
  }

  return <View className='stage'>
    <Tape>{title}</Tape>
    <View className={`manifest${failure ? ' is-error' : ''}`}>
      <View className='manifest-art' aria-hidden />
      <View className='manifest-title'>
        {failure ? <Text>{failure.title}</Text> : <>
          <Text>{live ? '正在准备' : '正在打开'}</Text>
          <Text className='manifest-emphasis'>{live ? '正在准备题目' : '这组练习'}</Text>
        </>}
      </View>
      <View className='spot' aria-hidden />
    </View>
    {failure ? <View>
      <Text className='stage-note'>{failure.description}</Text>
      {failure.requestId && <Text className='stage-note'>请求编号 {failure.requestId}</Text>}
    </View> : live && <>
      <View className='step current'>
        <Text>{phase}</Text>
        <Text className='generation-clock'>已等 {formatElapsed(startedAt, now)}</Text>
      </View>
      <Text className='stage-note'>{connecting
        ? '正在重新连接，作业会在后台继续。'
          : videoSource
            ? videoProcessingNotice(status?.phase)
        : status?.source === 'WEBPAGE'
          ? '正在读取网页并核对正文依据；如果页面需要登录或无法提取，可以粘贴正文后再生成。'
        : now - startedAt >= 30_000
          ? '查资料和逐题核对有时会久一点。可以先回首页，稍后接着看。'
          : '题组通过核验后会自动保存。'}</Text>
    </>}
    <View className='actions'>
      {failure?.retry === 'same' && <Action onClick={() => {
        setFailure(undefined)
        setRetryTrigger((version) => version + 1)
      }}>重试连接</Action>}
      {failure?.retry === 'new' && <Action onClick={onStartAgain}>重新生成</Action>}
      <Action secondary onClick={() => onCancel(Boolean(failure))}>{failure ? '换个主题' : live ? '返回首页，稍后查看' : '返回首页'}</Action>
    </View>
  </View>
}
