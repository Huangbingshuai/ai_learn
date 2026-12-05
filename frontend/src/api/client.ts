import Taro from '@tarojs/taro'
import { makeKey, prunePendingGenerations } from '../features/flow'
import { createPreviewApi } from './preview'
import { createRequestClient, readResponse, RequestError, type RequestOptions, type Session } from './request'
import type { AiSummary, AnswerReceipt, Attempt, BodyFor, CoinLedgerPage, GenerationJob, LearningRecord, Mistake, MistakePage, MistakeStatus, ProfileStats, QuizGroup, RecordPage, TopicList, UserProfile } from './types'

const SESSION_KEY = __QINGZHI_BROWSER_PREVIEW__ ? 'qingzhi.preview.session.v1'
  : __QINGZHI_DEV_AUTH__ ? 'qingzhi.session.dev.v1' : 'qingzhi.session.wechat.v1'
const DEVICE_KEY = __QINGZHI_BROWSER_PREVIEW__ ? 'qingzhi.preview.device.v1' : 'qingzhi.device.v1'

function readSaved<T>(key: string): T | undefined {
  try {
    return Taro.getStorageSync<T>(key) || undefined
  } catch {
    return undefined
  }
}

function save<T>(key: string, value?: T) {
  try {
    if (value === undefined) Taro.removeStorageSync(key)
    else Taro.setStorageSync(key, value)
  } catch {
    // The current session remains usable when local storage isn't available.
  }
}

async function transport({ path, method = 'GET', data, idempotencyKey }: RequestOptions, token?: string) {
  if (!__QINGZHI_API_BASE_URL__) {
    throw new RequestError('CONFIGURATION', '学习服务暂未配置，请稍后再试。', 0)
  }
  const header: Record<string, string> = { 'Content-Type': 'application/json' }
  if (token) header.Authorization = `Bearer ${token}`
  if (idempotencyKey) header['Idempotency-Key'] = idempotencyKey
  const retryableRequest = method === 'GET' || Boolean(idempotencyKey)
  try {
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await Taro.request<unknown>({ url: __QINGZHI_API_BASE_URL__ + path, method, data, header, timeout: 15000 })
      } catch (error) {
        if (!retryableRequest || attempt >= 1) throw error
        await new Promise((resolve) => setTimeout(resolve, 500))
      }
    }
  } catch {
    throw new RequestError('NETWORK', '连接中断了，检查网络后再试。', 0, true)
  }
}

function uploadTransport(
  path: string,
  filePath: string,
  formData: Record<string, string>,
  token: string,
  onProgress?: (value: number) => void,
) {
  return new Promise<{ statusCode: number; data: unknown }>((resolve, reject) => {
    if (!__QINGZHI_API_BASE_URL__) {
      reject(new RequestError('CONFIGURATION', '学习服务暂未配置，请稍后再试。', 0))
      return
    }
    const task = Taro.uploadFile({
      url: `${__QINGZHI_API_BASE_URL__}${path}`,
      filePath,
      name: 'file',
      formData,
      header: { Authorization: `Bearer ${token}` },
      success(response) {
        let data: unknown = response.data
        if (typeof data === 'string') {
          try { data = JSON.parse(data) as unknown } catch { data = {} }
        }
        resolve({ statusCode: response.statusCode, data })
      },
      fail() {
        reject(new RequestError('NETWORK', '上传中断了，检查网络后再试。', 0, true))
      },
    })
    task.onProgressUpdate(({ progress }) => onProgress?.(progress))
  })
}

async function uploadWithSession<T>(path: string, filePath: string, formData: Record<string, string>, onProgress?: (value: number) => void): Promise<T> {
  let current = await request.session()
  let response = await uploadTransport(path, filePath, formData, current.accessToken, onProgress)
  if (response.statusCode === 401) {
    request.clearSession()
    current = await request.session()
    response = await uploadTransport(path, filePath, formData, current.accessToken, onProgress)
  }
  return readResponse<T>(response)
}

let businessSession = readSaved<Session>(SESSION_KEY)
let activeUserId: string | undefined = businessSession?.userId
let knowledgeDocumentCache: { userId: string; items: KnowledgeDocument[] } | undefined
let knowledgeDocumentRequest: { userId: string; promise: Promise<{ items: KnowledgeDocument[] }> } | undefined

function cacheKnowledgeDocument(document: KnowledgeDocument) {
  if (!activeUserId || knowledgeDocumentCache?.userId !== activeUserId) return
  knowledgeDocumentCache = {
    userId: activeUserId,
    items: [document, ...knowledgeDocumentCache.items.filter((item) => item.documentId !== document.documentId)],
  }
}

const request = createRequestClient({
  transport,
  readSession: () => businessSession,
  saveSession(session) {
    businessSession = session
    if (activeUserId !== session?.userId) {
      knowledgeDocumentCache = undefined
      knowledgeDocumentRequest = undefined
    }
    activeUserId = session?.userId
    save(SESSION_KEY, session)
  },
  async login() {
    if (__QINGZHI_DEV_AUTH__) {
      const deviceId = readSaved<string>(DEVICE_KEY) || makeKey()
      save(DEVICE_KEY, deviceId)
      return readResponse<Session>(await transport({ path: '/v1/dev/auth', method: 'POST', data: { deviceId } satisfies BodyFor<'/v1/dev/auth', 'post'> }))
    }

    let code: string
    try {
      const loginResult = await Taro.login()
      code = loginResult.code
    } catch {
      throw new RequestError('WECHAT_LOGIN', '微信登录暂未完成，请重试。', 401, true)
    }
    if (!code) throw new RequestError('WECHAT_LOGIN', '微信登录暂未完成，请重试。', 401, true)
    return readResponse<Session>(await transport({ path: '/v1/auth/wechat', method: 'POST', data: { code } satisfies BodyFor<'/v1/auth/wechat', 'post'> }))
  },
})

const liveApi = {
  cachedKnowledgeDocuments: () => knowledgeDocumentCache && knowledgeDocumentCache.userId === activeUserId
    ? [...knowledgeDocumentCache.items]
    : undefined,
  knowledgeDocuments: async () => {
    const session = await request.session()
    const userId = session.userId
    if (knowledgeDocumentRequest?.userId === userId) return knowledgeDocumentRequest.promise
    const promise = request<{ items: KnowledgeDocument[] }>({ path: '/v1/knowledge-documents' })
      .then((page) => {
        if (activeUserId === userId) knowledgeDocumentCache = { userId, items: page.items }
        return page
      })
      .finally(() => {
        if (knowledgeDocumentRequest?.promise === promise) knowledgeDocumentRequest = undefined
      })
    knowledgeDocumentRequest = { userId, promise }
    return promise
  },
  knowledgeDocument: (id: string) => request<KnowledgeDocument>({ path: `/v1/knowledge-documents/${encodeURIComponent(id)}` }),
  knowledgeDocumentContent: (id: string) => request<KnowledgeDocumentContent>({ path: `/v1/knowledge-documents/${encodeURIComponent(id)}/content` }),
  renameKnowledgeDocument: async (id: string, filename: string) => {
    const document = await request<KnowledgeDocument>({
      path: `/v1/knowledge-documents/${encodeURIComponent(id)}`,
      method: 'PATCH',
      data: { filename },
    })
    cacheKnowledgeDocument(document)
    return document
  },
  uploadKnowledgeDocument: async (filePath: string, originalFilename: string, onProgress?: (value: number) => void) => {
    const document = await uploadWithSession<KnowledgeDocument>('/v1/knowledge-documents', filePath, {
      original_filename: originalFilename,
    }, onProgress)
    cacheKnowledgeDocument(document)
    return document
  },
  retryKnowledgeDocument: async (id: string) => {
    const document = await request<KnowledgeDocument>({ path: `/v1/knowledge-documents/${encodeURIComponent(id)}/retry`, method: 'POST' })
    cacheKnowledgeDocument(document)
    return document
  },
  deleteKnowledgeDocument: async (id: string) => {
    await request<void>({ path: `/v1/knowledge-documents/${encodeURIComponent(id)}`, method: 'DELETE' })
    if (activeUserId && knowledgeDocumentCache?.userId === activeUserId) {
      knowledgeDocumentCache = {
        userId: activeUserId,
        items: knowledgeDocumentCache.items.filter((document) => document.documentId !== id),
      }
    }
  },
  shop: () => request<ShopView>({ path: '/v1/shop' }),
  redeemOutfit: (itemId: string, expectedPrice: number, idempotencyKey: string) => request<RedemptionView>({
    path: '/v1/shop/redemptions', method: 'POST', data: { itemId, expectedPrice }, idempotencyKey,
  }),
  redeemBackground: (itemId: string, expectedPrice: number, idempotencyKey: string) => request<RedemptionView>({
    path: '/v1/shop/background-redemptions', method: 'POST', data: { itemId, expectedPrice }, idempotencyKey,
  }),
  equipOutfit: (itemId: string | null) => request<{ equippedItemId: string | null }>({
    path: '/v1/me/equipped-outfit', method: 'PUT', data: { itemId },
  }),
  equipBackground: (itemId: string | null) => request<{ equippedBackgroundId: string | null }>({
    path: '/v1/me/equipped-background', method: 'PUT', data: { itemId },
  }),
  favorites: () => request<{ items: { fingerprint: string; topicKey: string; topicTitle: string; questionCreatedAt: string | null }[] }>({ path: '/v1/favorites' }),
  favoriteStatus: (attemptId: string, questionId: string) => request<{ fingerprint: string; favorited: boolean }>({ path: `/v1/attempts/${encodeURIComponent(attemptId)}/favorites/${encodeURIComponent(questionId)}` }),
  addFavorite: (attemptId: string, questionId: string) => request<{ fingerprint: string }>({ path: `/v1/attempts/${encodeURIComponent(attemptId)}/favorites/${encodeURIComponent(questionId)}`, method: 'PUT' }),
  removeFavorite: (fingerprint: string) => request<void>({ path: `/v1/favorites/${encodeURIComponent(fingerprint)}`, method: 'DELETE' }),
  startFavoritePractice: (fingerprint: string, idempotencyKey: string) => request<Attempt>({ path: `/v1/favorites/${encodeURIComponent(fingerprint)}/practice`, method: 'POST', idempotencyKey }),
  profile: async () => {
    const profile = await request<UserProfile>({ path: '/v1/me' })
    activeUserId = profile.userId
    return profile
  },
  updateProfile: (nickname: string | null) => request<UserProfile>({
    path: '/v1/me', method: 'PATCH', data: { nickname } satisfies BodyFor<'/v1/me', 'patch'>,
  }),
  profileStats: () => request<ProfileStats>({ path: '/v1/me/stats' }),
  coinLedger: (cursor?: string, category?: 'GAIN' | 'SPEND') => {
    const params = ['limit=20']
    if (cursor) params.push(`cursor=${encodeURIComponent(cursor)}`)
    if (category) params.push(`category=${category}`)
    return request<CoinLedgerPage>({ path: `/v1/coin-ledger?${params.join('&')}` })
  },
  topics: (cursor?: string) => request<TopicList>({
    path: '/v1/topics' + (cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''),
  }),
  deleteTopic: (topicKey: string) => request<void>({
    path: `/v1/topics/${encodeURIComponent(topicKey)}`, method: 'DELETE',
  }),
  savedQuiz: (topicKey: string, quizId?: string) => request<QuizGroup>({
    path: `/v1/topics/${encodeURIComponent(topicKey)}/quiz${quizId ? `?quizId=${encodeURIComponent(quizId)}` : ''}`, method: 'POST',
  }),
  generate: (data: TopicInput, idempotencyKey: string) => request<GenerationJob>({
    path: '/v1/generation-jobs', method: 'POST', data: { ...data, source: data.source ?? 'TOPIC' } satisfies BodyFor<'/v1/generation-jobs', 'post'>, idempotencyKey,
  }),
  job: (id: string) => request<GenerationJob>({ path: `/v1/generation-jobs/${encodeURIComponent(id)}` }),
  currentJob: () => request<GenerationJob | null>({ path: '/v1/generation-jobs/current' }),
  activeAttempts: () => request<{ items: Attempt[] }>({ path: '/v1/attempts/active' }),
  saveDraft: (attemptId: string, selectedOptionIds: string[], questionIndex?: number) => request<Attempt>({
    path: `/v1/attempts/${encodeURIComponent(attemptId)}/draft${questionIndex === undefined ? '' : `?questionIndex=${questionIndex}`}`, method: 'PUT', data: { selectedOptionIds },
  }),
  startAttempt: (quizId: string, idempotencyKey: string) => request<Attempt>({
    path: '/v1/attempts', method: 'POST', data: { quizId } satisfies BodyFor<'/v1/attempts', 'post'>, idempotencyKey,
  }),
  latestAttempt: (quizId: string) => request<Attempt>({ path: `/v1/quizzes/${encodeURIComponent(quizId)}/latest-attempt` }),
  attempt: (id: string, questionIndex?: number) => request<Attempt>({
    path: `/v1/attempts/${encodeURIComponent(id)}${questionIndex === undefined ? '' : `?questionIndex=${questionIndex}`}`,
  }),
  answer: (attemptId: string, questionId: string, selectedOptionIds: string[]) => request<AnswerReceipt>({
    path: `/v1/attempts/${encodeURIComponent(attemptId)}/answers/${encodeURIComponent(questionId)}`,
    method: 'PUT', data: { selectedOptionIds } satisfies BodyFor<'/v1/attempts/{attempt_id}/answers/{question_id}', 'put'>,
  }),
  attemptAnswer: (attemptId: string, questionIndex: number) => request<AnswerReceipt>({
    path: `/v1/attempts/${encodeURIComponent(attemptId)}/answers/${questionIndex}`,
  }),
  records: (cursor?: string, since?: string) => request<RecordPage>({
    path: '/v1/records?limit=20'
      + (cursor ? `&cursor=${encodeURIComponent(cursor)}` : '')
      + (since ? `&since=${encodeURIComponent(since)}` : ''),
  }),
  record: (id: string) => request<LearningRecord>({ path: `/v1/records/${encodeURIComponent(id)}` }),
  mistakes: (status?: MistakeStatus, topicKey?: string, cursor?: string) => {
    const params = ['limit=20']
    if (status) params.push(`status=${encodeURIComponent(status)}`)
    if (topicKey) params.push(`topicKey=${encodeURIComponent(topicKey)}`)
    if (cursor) params.push(`cursor=${encodeURIComponent(cursor)}`)
    return request<MistakePage>({ path: `/v1/mistakes?${params.join('&')}` })
  },
  mistake: (fingerprint: string) => request<Mistake>({
    path: `/v1/mistakes/${encodeURIComponent(fingerprint)}`,
  }),
  updateMistake: (fingerprint: string, status: MistakeStatus) => request<Mistake>({
    path: `/v1/mistakes/${encodeURIComponent(fingerprint)}`,
    method: 'PATCH',
    data: { status } satisfies BodyFor<'/v1/mistakes/{fingerprint}', 'patch'>,
  }),
  removeMistake: (fingerprint: string) => request<void>({
    path: `/v1/mistakes/${encodeURIComponent(fingerprint)}`,
    method: 'DELETE',
  }),
  startMistakePractice: (fingerprint: string, idempotencyKey: string) => request<Attempt>({
    path: `/v1/mistakes/${encodeURIComponent(fingerprint)}/practice`, method: 'POST', idempotencyKey,
  }),
  retrySummary: (id: string, idempotencyKey: string) => request<AiSummary>({
    path: `/v1/records/${encodeURIComponent(id)}/ai-summary/retry`, method: 'POST', idempotencyKey,
  }),
}

export type ApiClient = typeof liveApi
export const api: ApiClient = __QINGZHI_BROWSER_PREVIEW__ ? createPreviewApi() : liveApi

export type KnowledgeDocument = {
  documentId: string
  filename: string
  mediaType: string
  sizeBytes: number
  status: 'QUEUED' | 'EXTRACTING' | 'CHUNKING' | 'EMBEDDING' | 'READY' | 'FAILED'
  stage?: string | null
  progress: number
  processedUnits: number
  totalUnits?: number | null
  errorCode?: string | null
  errorMessage?: string | null
  createdAt: string
  updatedAt: string
}

export type KnowledgeDocumentContentBlock = {
  type: 'text' | 'image' | 'placeholder'
  text?: string | null
  url?: string | null
  mimeType?: string | null
  alt?: string | null
}

export type KnowledgeDocumentContent = {
  documentId: string
  filename: string
  content: string
  blocks?: KnowledgeDocumentContentBlock[]
}

export type TopicInput =
  | { topic: string; source?: 'TOPIC'; documentId?: never }
  | { topic: string; source: 'RAG'; documentId: string }
  | { topicKey: string; source?: 'TOPIC'; documentId?: never }
export type ShopView = import('./schema').components['schemas']['ShopView']
export type ShopItem = import('./schema').components['schemas']['ShopItem']
export type ShopBackgroundItem = import('./schema').components['schemas']['ShopBackgroundItem']
export type RedemptionView = import('./schema').components['schemas']['RedemptionView']
export type PendingGeneration = {
  kind: 'generate'
  input: TopicInput
  title: string
  key: string
  requestedAt: number
  jobId?: string
  status?: GenerationJob['status']
  phase?: GenerationJob['phase']
}

function userStorageKey(key: string) {
  return `${key}.${activeUserId ?? 'unresolved'}`
}

export function readPendingGenerations(): PendingGeneration[] {
  const entries = readSaved<PendingGeneration[]>(userStorageKey(`${SESSION_KEY}.generation.v1`))
  if (!Array.isArray(entries)) return []
  const valid = entries.filter((entry) => entry?.kind === 'generate' && typeof entry.key === 'string'
    && typeof entry.requestedAt === 'number'
    && typeof entry.title === 'string' && entry.input && typeof entry.input === 'object'
    && ('topic' in entry.input
      ? typeof entry.input.topic === 'string'
      : typeof entry.input.topicKey === 'string'))
  return prunePendingGenerations(valid)
}

export function savePendingGenerations(entries: PendingGeneration[]) {
  save(userStorageKey(`${SESSION_KEY}.generation.v1`), entries.length ? entries : undefined)
}
