import type { ApiClient, KnowledgeDocument, KnowledgeDocumentContent, TopicInput } from './client'
import type {
  AnswerReceipt, Attempt, CoinLedgerItem, Evidence, LearningRecord, Mistake, MistakePage,
  MistakeStatus, ProfileStats, Question, RecordItem, Topic, UserProfile,
} from './types'

const now = '2026-12-01T22:22:00+08:00'
const expiry = '2027-01-01T00:00:00+08:00'
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T

const loopEvidence: Evidence[] = [{
  evidenceId: 'evidence-loop-ernie',
  text: 'ERNIE 5.5 Flash Preview 支持 1M tokens 长上下文，适合处理代码库、任务日志等复杂输入。',
  sourceTitle: 'LoopEngineering',
  sourceOrganization: null,
  sourceUrl: null,
  verifiedAt: '2026-11-30T22:09:00+08:00',
  sourceType: 'document',
  location: '第 4 页',
}]

function evidenceFor(topicTitle: string, question?: Question): Evidence[] {
  const topicEvidence: Evidence = topicTitle === '太阳系与行星科学.pdf'
    ? {
      evidenceId: question?.stem.includes('公转') ? 'evidence-solar-orbit' : 'evidence-solar-jupiter',
      text: question?.stem.includes('公转')
        ? '地球绕太阳公转一周约为一年。'
        : '木星是太阳系中体积最大的行星。',
      sourceTitle: topicTitle, sourceOrganization: null, sourceUrl: null,
      verifiedAt: '2026-12-01T01:40:00+08:00', sourceType: 'document', location: '第 3 页',
    }
    : topicTitle === '中国传统建筑的结构与营造.docx'
      ? {
        evidenceId: question?.stem.includes('斗拱') ? 'evidence-architecture-dougong' : 'evidence-architecture-beam',
        text: question?.stem.includes('斗拱')
          ? '斗拱位于柱与屋檐之间，可传递屋顶荷载并支撑出檐。'
          : '抬梁式构架的梁沿进深方向布置，逐层抬高以承托屋脊。',
        sourceTitle: topicTitle, sourceOrganization: null, sourceUrl: null,
        verifiedAt: '2026-11-30T22:06:00+08:00', sourceType: 'document', location: '第 2 页',
      }
      : topicTitle === 'LoopEngineering'
        ? loopEvidence[0]
        : {
          evidenceId: `evidence-${topicTitle.toLowerCase().replace(/[^a-z0-9]+/g, '-') || 'topic'}`,
          text: `本练习根据资料“${topicTitle}”整理，答案可在对应段落中核对。`,
          sourceTitle: topicTitle, sourceOrganization: null, sourceUrl: null,
          verifiedAt: now, sourceType: 'document', location: '第 1 页',
        }
  return [clone(topicEvidence)]
}

function questionFor(topicTitle: string, index: number): Question {
  const loopFinal = topicTitle === 'LoopEngineering' && index === 11
  const stems: Record<string, string[]> = {
    LoopEngineering: [
      'LoopEngineering 中，先明确验收标准有什么作用？',
      '长上下文模型适合处理哪类输入？',
    ],
    '中国传统建筑的结构与营造.docx': [
      '中国传统木构建筑中，斗拱通常位于什么位置？',
      '抬梁式构架的梁主要沿哪个方向布置？',
    ],
    '太阳系与行星科学.pdf': [
      '太阳系中体积最大的行星是哪一颗？',
      '地球绕太阳公转一周大约需要多久？',
    ],
  }
  const choices = stems[topicTitle] ?? [`关于“${topicTitle}”，下面哪项说法正确？`]
  return {
    questionId: `${topicTitle.toLowerCase().replace(/[^a-z0-9]+/g, '-') || 'topic'}-${index + 1}`,
    type: 'single',
    stem: loopFinal
      ? 'ERNIE 5.5 Flash Preview 版本因其支持 1M tokens 长上下文，特别适合处理代码库、任务日志等复杂输入。'
      : choices[index % choices.length],
    options: loopFinal
      ? [{ optionId: 'A', text: '正确' }, { optionId: 'B', text: '错误' }]
      : [{ optionId: 'A', text: '正确' }, { optionId: 'B', text: '错误' }, { optionId: 'C', text: '以上都不是' }],
    index,
    aiGenerated: false,
  }
}

function receiptFor(question: Question, selectedOptionIds: string[], isCorrect: boolean,
  answeredCount: number, totalQuestions: number, recordId?: string, topicTitle = 'LoopEngineering'): AnswerReceipt {
  const explanation = topicTitle === 'LoopEngineering' && question.questionId.includes('loopengineering-12')
    ? '正确。材料说明该版本支持 1M tokens 长上下文，适合处理代码库与任务日志等复杂输入。'
    : topicTitle === '太阳系与行星科学.pdf'
      ? question.stem.includes('公转') ? '地球绕太阳公转一周约为一年。' : '木星是太阳系中体积最大的行星。'
      : topicTitle === '中国传统建筑的结构与营造.docx'
        ? question.stem.includes('斗拱') ? '斗拱位于柱与屋檐之间，能够传递屋顶荷载并支撑出檐。' : '抬梁式构架通过沿进深方向布置的梁逐层抬高，承托屋脊。'
        : '先回到资料中的定义与例子，再核对选项描述。题目依据列出了可直接验证的信息。'
  return {
    question,
    selectedOptionIds,
    correctOptionIds: ['A'],
    isCorrect,
    explanation,
    evidence: evidenceFor(topicTitle, question),
    answeredCount,
    totalQuestions,
    coinDelta: isCorrect ? 1 : -5,
    coinBalance: 100,
    coinSettlementNew: true,
    recordId,
  }
}

function makeRecord(recordId: string, topicTitle: string, completedAt: string, totalQuestions: number,
  correctCount: number, attemptId: string): LearningRecord {
  const answers = Array.from({ length: totalQuestions }, (_, index) => {
    const isCorrect = index < correctCount && !(topicTitle === 'LoopEngineering' && index === 11)
    const question = questionFor(topicTitle, index)
    return receiptFor(question, [isCorrect ? 'A' : 'B'], isCorrect, index + 1, totalQuestions, recordId, topicTitle)
  })
  const recordEvidence = evidenceFor(topicTitle)
  return {
    recordId,
    topicTitle,
    completedAt,
    totalQuestions,
    correctCount,
    attemptId,
    takeaways: [{ text: '用资料中的定义和例子核验关键结论。', evidenceIds: [recordEvidence[0].evidenceId] }],
    takeawayEvidence: recordEvidence,
    answers,
    aiSummary: {
      status: 'SUCCEEDED',
      content: {
        knowledgeReview: [{ text: '掌握主题中的核心概念。', questionIds: answers.slice(0, 2).map((item) => item.question.questionId), evidenceIds: [recordEvidence[0].evidenceId] }],
        mistakeNotes: [{ text: '复习本次答错的选项。', questionIds: answers.filter((item) => !item.isCorrect).map((item) => item.question.questionId), evidenceIds: [recordEvidence[0].evidenceId] }],
        reviewSuggestions: [{ text: '稍后再做一遍错题。', questionIds: answers.filter((item) => !item.isCorrect).map((item) => item.question.questionId), evidenceIds: [recordEvidence[0].evidenceId] }],
      },
    },
    coinDelta: correctCount - (totalQuestions - correctCount) * 5,
    coinBalance: 100,
  } as LearningRecord
}

const records: LearningRecord[] = [
  makeRecord('record-china', '中国传统建筑的结构与营造.docx', '2026-11-30T22:13:00+08:00', 7, 3, 'attempt-china'),
  makeRecord('record-loop', 'LoopEngineering', '2026-11-30T22:10:00+08:00', 12, 4, 'attempt-loop'),
  makeRecord('record-claude', 'ClaudeCode 是什么', '2026-11-30T17:03:00+08:00', 11, 7, 'attempt-claude'),
  makeRecord('record-architecture-old', '中国传统建筑的结构与营造.docx', '2026-11-30T16:39:41+08:00', 7, 4, 'attempt-architecture-old'),
]

const user: UserProfile = { userId: 'prototype-user', nickname: '椎名林和', coinBalance: 100 }
const profileStats: ProfileStats = { completedSets: 23, answeredQuestions: 234, correctAnswers: 96, accuracyPercent: 41 }

const topics: Topic[] = [
  { topicKey: 'solar-system', quizId: 'quiz-solar', title: '太阳系与行星科学.pdf', createdAt: '2026-12-01T01:40:16+08:00', originalInput: '学习这个文档', art: 'topic', canDelete: true, attemptId: 'attempt-solar-active', answeredCount: 4, totalQuestions: 8, attemptStatus: 'ACTIVE' },
  { topicKey: 'traditional-architecture', quizId: 'quiz-china', title: '中国传统建筑的结构与营造.docx', createdAt: '2026-11-30T22:12:46+08:00', originalInput: '学习这个文档', art: 'topic', canDelete: true, attemptId: 'attempt-china', answeredCount: 7, totalQuestions: 7, attemptStatus: 'PASSED' },
  { topicKey: 'loopengineering', quizId: 'quiz-loop', title: 'LoopEngineering', createdAt: '2026-11-30T22:09:01+08:00', originalInput: '什么是LoopEngineering?', art: 'topic', canDelete: true, attemptId: 'attempt-loop', answeredCount: 12, totalQuestions: 12, attemptStatus: 'PASSED' },
  { topicKey: 'claudecode', quizId: 'quiz-claude', title: 'ClaudeCode 是什么', createdAt: '2026-11-30T17:03:02+08:00', originalInput: 'ClaudeCode是什么?', art: 'topic', canDelete: true, attemptId: 'attempt-claude', answeredCount: 11, totalQuestions: 11, attemptStatus: 'PASSED' },
  { topicKey: 'traditional-architecture-old', quizId: 'quiz-architecture-old', title: '中国传统建筑的结构与营造.docx', createdAt: '2026-11-30T16:39:41+08:00', originalInput: '学习这个文档', art: 'topic', canDelete: true, attemptId: 'attempt-architecture-old', answeredCount: 4, totalQuestions: 7, attemptStatus: 'ACTIVE' },
]
for (let index = 6; index <= 21; index += 1) {
  topics.push({
    topicKey: `topic-${index}`,
    quizId: `quiz-${index}`,
    title: ['植物为什么向着太阳长？', '月亮为什么会变圆？', '为什么会有彩虹？'][index % 3],
    createdAt: `2026-11-${String(29 - (index % 20)).padStart(2, '0')}T${String(20 - (index % 8)).padStart(2, '0')}:18:00+08:00`,
    originalInput: '想弄懂这个问题', art: 'topic', canDelete: true, totalQuestions: 8,
  })
}

const documents: KnowledgeDocument[] = [
  { documentId: 'doc-solar', filename: '太阳系与行星科学.pdf', mediaType: 'application/pdf', sizeBytes: 1843200, status: 'READY', progress: 100, processedUnits: 42, totalUnits: 42, createdAt: '2026-12-01T01:35:00+08:00', updatedAt: '2026-12-01T01:40:00+08:00' },
  { documentId: 'doc-architecture', filename: '中国传统建筑的结构与营造.docx', mediaType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', sizeBytes: 934400, status: 'READY', progress: 100, processedUnits: 28, totalUnits: 28, createdAt: '2026-11-30T22:00:00+08:00', updatedAt: '2026-11-30T22:06:00+08:00' },
]
const solarDocumentContent: KnowledgeDocumentContent = {
  documentId: 'doc-solar', filename: '太阳系与行星科学.pdf',
  content: '太阳系由太阳以及受太阳引力约束的天体组成。木星是太阳系中体积最大的行星。地球绕太阳公转一周约为一年。',
  blocks: [{ type: 'text', text: '太阳系由太阳以及受太阳引力约束的天体组成。木星是太阳系中体积最大的行星。' }],
}
const architectureDocumentContent: KnowledgeDocumentContent = {
  documentId: 'doc-architecture', filename: '中国传统建筑的结构与营造.docx',
  content: '中国传统木构建筑中，斗拱位于柱与屋檐之间，能够传递屋顶荷载并支撑出檐。抬梁式构架通过沿进深方向布置的梁逐层抬高，承托屋脊。',
  blocks: [{ type: 'text', text: '斗拱位于柱与屋檐之间，能够传递屋顶荷载并支撑出檐。' }, { type: 'text', text: '抬梁式构架通过沿进深方向布置的梁逐层抬高，承托屋脊。' }],
}

const attempts = new Map<string, Attempt>()
const attemptReceipts = new Map<string, Map<number, AnswerReceipt>>()
let generationJob: ReturnType<typeof generationFor> | undefined

function attemptForRecord(record: LearningRecord): Attempt {
  const question = record.answers[record.answers.length - 1].question
  const result: Attempt = {
    quizId: `quiz-${record.recordId}`,
    quizExpiresAt: expiry,
    attemptId: record.attemptId,
    topicTitle: record.topicTitle,
    status: 'PASSED', purpose: 'LEARNING',
    answeredCount: record.totalQuestions,
    totalQuestions: record.totalQuestions,
    answeredQuestionIndexes: Array.from({ length: record.totalQuestions }, (_, index) => index),
    correctQuestionIndexes: record.answers.flatMap((answer, index) => answer.isCorrect ? [index] : []),
    question, recordId: record.recordId,
  }
  attempts.set(result.attemptId, result)
  attemptReceipts.set(result.attemptId, new Map(record.answers.map((answer) => [answer.question.index, answer])))
  return result
}
records.forEach(attemptForRecord)
const solarAttempt: Attempt = {
  quizId: 'quiz-solar', quizExpiresAt: expiry, attemptId: 'attempt-solar-active',
  topicTitle: '太阳系与行星科学.pdf', status: 'ACTIVE', purpose: 'LEARNING',
  answeredCount: 4, totalQuestions: 8,
  answeredQuestionIndexes: [0, 1, 2, 3], correctQuestionIndexes: [0, 1],
  question: questionFor('太阳系与行星科学.pdf', 4), draftOptionIds: [],
}
attempts.set(solarAttempt.attemptId, solarAttempt)
attemptReceipts.set(solarAttempt.attemptId, new Map(Array.from({ length: 4 }, (_, index) => [
    index, receiptFor(questionFor(solarAttempt.topicTitle, index), [index < 2 ? 'A' : 'B'], index < 2, index + 1, solarAttempt.totalQuestions, undefined, solarAttempt.topicTitle),
])))

const mistakes: Mistake[] = [
  ...records.flatMap((record) => record.answers.filter((answer) => !answer.isCorrect).slice(0, 1).map((answer, index) => ({
    fingerprint: `mistake-${record.recordId}-${index}`,
    question: { ...answer.question, correctOptionIds: answer.correctOptionIds, explanation: answer.explanation, evidenceIds: answer.evidence.map((item) => item.evidenceId) },
    latestReceipt: answer,
    topicKey: record.recordId.includes('loop') ? 'loopengineering' : 'traditional-architecture',
    topicTitle: record.topicTitle,
    questionCreatedAt: record.completedAt,
    wrongCount: 1,
    firstWrongAt: record.completedAt,
    lastWrongAt: record.completedAt,
    status: 'to_review' as MistakeStatus,
    masteredAt: null,
  } as unknown as Mistake))),
]
let favorites = [
  { fingerprint: 'mistake-record-loop-0', topicKey: 'loopengineering', topicTitle: 'LoopEngineering', questionCreatedAt: '2026-11-30T22:10:00+08:00' },
  { fingerprint: 'mistake-record-china-0', topicKey: 'traditional-architecture', topicTitle: '中国传统建筑的结构与营造.docx', questionCreatedAt: '2026-11-30T22:13:00+08:00' },
]

const ledger: CoinLedgerItem[] = [
  { transactionId: 'ledger-1', category: 'GAIN', entryType: 'ANSWER_CORRECT', title: '回答正确', description: '中国传统建筑的结构与营造.docx', coinDelta: 1, balanceAfter: 100, createdAt: '2026-11-30T22:13:00+08:00' },
  { transactionId: 'ledger-2', category: 'SPEND', entryType: 'ANSWER_WRONG', title: '回答错误', description: 'LoopEngineering', coinDelta: -5, balanceAfter: 99, createdAt: '2026-11-30T22:10:00+08:00' },
  { transactionId: 'ledger-3', category: 'GAIN', entryType: 'ANSWER_CORRECT', title: '回答正确', description: 'ClaudeCode 是什么', coinDelta: 1, balanceAfter: 104, createdAt: '2026-11-30T17:03:00+08:00' },
]

const shopState = {
  coinBalance: 100,
  equippedItemId: 'yue' as string | null,
  equippedBackgroundId: null as string | null,
  items: [
    { id: 'lin', name: '小林同学', price: 80, owned: true, equipped: false },
    { id: 'chen', name: '小辰同学', price: 120, owned: false, equipped: false },
    { id: 'yue', name: '小悦同学', price: 160, owned: true, equipped: true },
  ],
  backgrounds: [
    { id: 'morning', name: '晨光书房', price: 60, owned: false, equipped: false },
    { id: 'garden', name: '薄荷花园', price: 60, owned: false, equipped: false },
  ],
}

function topicForKey(topicKey: string) { return topics.find((topic) => topic.topicKey === topicKey) }
function generationFor(input: TopicInput) {
  const title = 'topic' in input ? input.topic : topicForKey(input.topicKey)?.title ?? input.topicKey
  return {
    jobId: 'job-preview-current', status: 'SUCCEEDED' as const, topicTitle: title,
    source: input.source === 'RAG' ? 'RAG' as const : 'TOPIC' as const,
    phase: 'FINALIZING' as const, studyScope: 'FOCUSED' as const,
    coverageProgress: { completedBatches: 1, totalBatches: 1 },
    createdAt: now, quizId: `quiz-generated-${Date.now()}`, quizExpiresAt: expiry,
  }
}

function makeAttempt(topicTitle: string, quizId: string, totalQuestions = 8, purpose: Attempt['purpose'] = 'LEARNING', question = 0): Attempt {
  const result: Attempt = {
    quizId, quizExpiresAt: expiry, attemptId: `attempt-preview-${Date.now()}`,
    topicTitle, status: 'ACTIVE', purpose, answeredCount: 0, totalQuestions,
    answeredQuestionIndexes: [], correctQuestionIndexes: [],
    question: questionFor(topicTitle, question), draftOptionIds: [],
  }
  attempts.set(result.attemptId, result)
  attemptReceipts.set(result.attemptId, new Map())
  return result
}

function makeDynamicRecord(attempt: Attempt): LearningRecord {
  const answers = [...(attemptReceipts.get(attempt.attemptId)?.values() ?? [])].sort((a, b) => a.question.index - b.question.index)
  const correctCount = answers.filter((answer) => answer.isCorrect).length
  const recordEvidence = evidenceFor(attempt.topicTitle)
  const record = {
    recordId: `record-${attempt.attemptId}`,
    topicTitle: attempt.topicTitle,
    completedAt: now,
    totalQuestions: attempt.totalQuestions,
    correctCount,
    attemptId: attempt.attemptId,
    takeaways: [{ text: '回看题目依据，巩固容易混淆的概念。', evidenceIds: [recordEvidence[0].evidenceId] }],
    takeawayEvidence: recordEvidence,
    answers,
    aiSummary: { status: 'SUCCEEDED' as const, content: { knowledgeReview: [], mistakeNotes: [], reviewSuggestions: [] } },
    coinDelta: 0, coinBalance: user.coinBalance,
  } as LearningRecord
  records.unshift(record)
  return record
}

export function createPreviewApi(): ApiClient {
  const previewApi = {
    cachedKnowledgeDocuments: () => clone(documents),
    knowledgeDocuments: async () => ({ items: clone(documents) }),
    knowledgeDocument: async (id: string) => clone(documents.find((item) => item.documentId === id) ?? documents[0]),
    knowledgeDocumentContent: async (id: string) => {
      const document = documents.find((item) => item.documentId === id)
      const content = id === 'doc-architecture' ? architectureDocumentContent : solarDocumentContent
      return { ...clone(content), documentId: id, filename: document?.filename ?? content.filename }
    },
    renameKnowledgeDocument: async (id: string, filename: string) => {
      const document = documents.find((item) => item.documentId === id)
      if (!document) throw new Error('资料不存在')
      document.filename = filename
      return clone(document)
    },
    uploadKnowledgeDocument: async (_filePath: string, originalFilename: string, onProgress?: (value: number) => void) => {
      onProgress?.(100)
      const document = { ...clone(documents[0]), documentId: `doc-preview-${documents.length}`, filename: originalFilename, createdAt: now, updatedAt: now }
      documents.unshift(document)
      return clone(document)
    },
    retryKnowledgeDocument: async (id: string) => clone(documents.find((item) => item.documentId === id) ?? documents[0]),
    deleteKnowledgeDocument: async (id: string) => { const index = documents.findIndex((item) => item.documentId === id); if (index >= 0) documents.splice(index, 1) },
    shop: async () => ({ ...clone(shopState), coinBalance: user.coinBalance }),
    redeemOutfit: async (itemId: string, expectedPrice: number) => {
      const item = shopState.items.find((candidate) => candidate.id === itemId)
      if (item && !item.owned && expectedPrice === item.price && user.coinBalance >= item.price) { user.coinBalance -= item.price; item.owned = true }
      return { itemId, price: expectedPrice, coinBalance: user.coinBalance }
    },
    redeemBackground: async (itemId: string, expectedPrice: number) => {
      const item = shopState.backgrounds.find((candidate) => candidate.id === itemId)
      if (item && !item.owned && expectedPrice === item.price && user.coinBalance >= item.price) { user.coinBalance -= item.price; item.owned = true }
      return { itemId, price: expectedPrice, coinBalance: user.coinBalance }
    },
    equipOutfit: async (itemId: string | null) => {
      if (itemId === null || shopState.items.some((item) => item.id === itemId && item.owned)) {
        shopState.equippedItemId = itemId
        shopState.items.forEach((item) => { item.equipped = item.id === itemId })
      }
      return { equippedItemId: shopState.equippedItemId }
    },
    equipBackground: async (itemId: string | null) => {
      if (itemId === null || shopState.backgrounds.some((item) => item.id === itemId && item.owned)) {
        shopState.equippedBackgroundId = itemId
        shopState.backgrounds.forEach((item) => { item.equipped = item.id === itemId })
      }
      return { equippedBackgroundId: shopState.equippedBackgroundId }
    },
    favorites: async () => ({ items: clone(favorites) }),
    favoriteStatus: async (attemptId: string, questionId: string) => {
      const fingerprint = `favorite-${attemptId}-${questionId}`
      return { fingerprint, favorited: favorites.some((item) => item.fingerprint === fingerprint || item.fingerprint.includes(questionId)) }
    },
    addFavorite: async (attemptId: string, questionId: string) => {
      const attempt = attempts.get(attemptId)
      const fingerprint = `favorite-${attemptId}-${questionId}`
      if (attempt && !favorites.some((item) => item.fingerprint === fingerprint)) favorites.unshift({ fingerprint, topicKey: attempt.topicTitle.toLowerCase(), topicTitle: attempt.topicTitle, questionCreatedAt: now })
      return { fingerprint }
    },
    removeFavorite: async (fingerprint: string) => { favorites = favorites.filter((item) => item.fingerprint !== fingerprint) },
    startFavoritePractice: async (fingerprint: string) => {
      const item = favorites.find((favorite) => favorite.fingerprint === fingerprint) ?? favorites[0]
      return makeAttempt(item?.topicTitle ?? 'LoopEngineering', 'quiz-favorite', 1, 'PRACTICE')
    },
    profile: async () => clone(user),
    updateProfile: async (nickname: string | null) => { user.nickname = nickname; return clone(user) },
    profileStats: async () => clone(profileStats),
    coinLedger: async (_cursor?: string, category?: 'GAIN' | 'SPEND') => ({ coinBalance: user.coinBalance, items: clone(ledger.filter((item) => !category || item.category === category)), nextCursor: null }),
    topics: async (cursor?: string) => {
      const start = cursor ? 20 : 0
      const items = topics.slice(start, start + 20)
      return { items: clone(items), nextCursor: start + 20 < topics.length ? 'preview-page-2' : null }
    },
    deleteTopic: async (topicKey: string) => { const index = topics.findIndex((topic) => topic.topicKey === topicKey); if (index >= 0) topics.splice(index, 1) },
    savedQuiz: async (topicKey: string, quizId?: string) => ({ quizId: quizId ?? topicForKey(topicKey)?.quizId ?? `quiz-${topicKey}`, quizExpiresAt: expiry }),
    generate: async (input: TopicInput) => { generationJob = generationFor(input); return clone(generationJob) },
    job: async (id: string) => clone(generationJob?.jobId === id ? generationJob : generationFor({ topic: '新的学习主题' })),
    currentJob: async () => null,
    activeAttempts: async () => ({ items: clone([...attempts.values()].filter((attempt) => attempt.status === 'ACTIVE' && attempt.purpose === 'LEARNING')) }),
    saveDraft: async (attemptId: string, selectedOptionIds: string[], questionIndex?: number) => {
      const attempt = attempts.get(attemptId)
      if (!attempt) throw new Error('练习不存在')
      const next = { ...attempt, ...(questionIndex !== undefined ? { question: questionFor(attempt.topicTitle, questionIndex) } : {}), draftOptionIds: selectedOptionIds }
      attempts.set(attemptId, next)
      return clone(next)
    },
    startAttempt: async (quizId: string) => {
      const topic = topics.find((item) => item.quizId === quizId)
      const generatedTitle = generationJob?.quizId === quizId ? generationJob.topicTitle : undefined
      return clone(makeAttempt(topic?.title ?? generatedTitle ?? '新的学习主题', quizId, topic?.totalQuestions ?? (quizId.includes('loop') ? 12 : 8)))
    },
    latestAttempt: async (quizId: string) => clone([...attempts.values()].find((attempt) => attempt.quizId === quizId) ?? makeAttempt('新的学习主题', quizId)),
    attempt: async (id: string, questionIndex?: number) => {
      const attempt = attempts.get(id)
      if (!attempt) throw new Error('练习不存在')
      const index = questionIndex ?? attempt.question?.index ?? 0
      return clone({ ...attempt, question: questionFor(attempt.topicTitle, index), ...(attemptReceipts.get(id)?.has(index) ? { draftOptionIds: attemptReceipts.get(id)?.get(index)?.selectedOptionIds } : {}) })
    },
    answer: async (attemptId: string, questionId: string, selectedOptionIds: string[]) => {
      const attempt = attempts.get(attemptId)
      if (!attempt) throw new Error('练习不存在')
      const question = attempt.question?.questionId === questionId ? attempt.question : questionFor(attempt.topicTitle, attempt.question?.index ?? 0)
      const isCorrect = selectedOptionIds.includes('A')
      const answered = new Set(attempt.answeredQuestionIndexes ?? [])
      answered.add(question.index)
      const correct = new Set(attempt.correctQuestionIndexes ?? [])
      if (isCorrect) correct.add(question.index); else correct.delete(question.index)
      const count = answered.size
      const complete = count >= attempt.totalQuestions
      const receipt = receiptFor(question, selectedOptionIds, isCorrect, count, attempt.totalQuestions, complete ? `record-${attemptId}` : undefined, attempt.topicTitle)
      attemptReceipts.get(attemptId)?.set(question.index, receipt)
      const next: Attempt = { ...attempt, answeredCount: count, answeredQuestionIndexes: [...answered], correctQuestionIndexes: [...correct], status: complete ? 'PASSED' : 'ACTIVE', recordId: complete ? receipt.recordId : undefined, draftOptionIds: [] }
      attempts.set(attemptId, next)
      if (complete) makeDynamicRecord(next)
      return clone(receipt)
    },
    attemptAnswer: async (attemptId: string, questionIndex: number) => {
      const receipt = attemptReceipts.get(attemptId)?.get(questionIndex)
      if (!receipt) throw new Error('这道题还没有作答')
      return clone(receipt)
    },
    records: async (_cursor?: string, since?: string) => {
      const items = records.filter((record) => !since || record.completedAt >= since).map(({ recordId, topicTitle, completedAt, totalQuestions, correctCount }) => ({ recordId, topicTitle, completedAt, totalQuestions, correctCount } as RecordItem))
      return { items: clone(items), nextCursor: null }
    },
    record: async (id: string) => clone(records.find((record) => record.recordId === id) ?? records[0]),
    mistakes: async (status?: MistakeStatus, topicKey?: string) => {
      const items = mistakes.filter((item) => (!status || item.status === status) && (!topicKey || item.topicKey === topicKey))
      const topicsByKey = [...new Map(items.map((item) => [item.topicKey, { topicKey: item.topicKey, title: item.topicTitle }])).values()]
      return { items: clone(items), nextCursor: null, pendingCount: mistakes.filter((item) => item.status === 'to_review').length, topics: topicsByKey } as MistakePage
    },
    mistake: async (fingerprint: string) => clone(mistakes.find((item) => item.fingerprint === fingerprint) ?? mistakes[0]),
    updateMistake: async (fingerprint: string, status: MistakeStatus) => {
      const item = mistakes.find((entry) => entry.fingerprint === fingerprint)
      if (!item) throw new Error('错题不存在')
      item.status = status
      item.masteredAt = status === 'mastered' ? now : null
      return clone(item)
    },
    removeMistake: async (fingerprint: string) => { const index = mistakes.findIndex((item) => item.fingerprint === fingerprint); if (index >= 0) mistakes.splice(index, 1) },
    startMistakePractice: async (fingerprint: string) => {
      const item = mistakes.find((mistake) => mistake.fingerprint === fingerprint) ?? mistakes[0]
      return makeAttempt(item.topicTitle, `quiz-mistake-${fingerprint}`, 1, 'PRACTICE')
    },
    retrySummary: async (id: string) => clone((records.find((record) => record.recordId === id) ?? records[0]).aiSummary),
  }
  return previewApi as unknown as ApiClient
}
