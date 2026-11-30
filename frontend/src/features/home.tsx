import { Button, Image, Text, Textarea, View } from '@tarojs/components'
import { useContext, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { api, type KnowledgeDocument } from '../api/client'
import { messageForError } from '../api/request'
import { BackgroundContext, OutfitContext, OutfitImage, type OutfitPose } from './outfits'
import { homeBackground, homeCharacter } from './home-cover'
import { coverExpressionAt, homeCharacterDialogue, type CoverExpression } from './home-cover-key'
import { Action, ComicRow, ErrorNote, Sheet } from '../components/comic'
import { MAX_TOPIC_LENGTH, topicInputError, topicLength } from './flow'
import { topicIdeas } from './topic-ideas'

export function HomeScreen({
  input, error, generating, generationProgress, currentAttemptId, selectedDocument, onEdit, onError, onGenerate, onNavigate, onSelectDocument,
}: {
  input: string
  error: string
  generating: boolean
  generationProgress?: ReactNode
  currentAttemptId?: string
  selectedDocument?: KnowledgeDocument
  onEdit: (input: string) => void
  onError: (message: string) => void
  onGenerate: (topic: string, documentId?: string) => void
  onSelectDocument: (document?: KnowledgeDocument) => void
  onNavigate: (destination: 'questionBank' | 'knowledgeLibrary' | 'mistakeBook' | 'favorites' | 'answer') => void
}) {
  const [ideaPage, setIdeaPage] = useState(0)
  const outfit = useContext(OutfitContext)
  const background = useContext(BackgroundContext)
  const [turnIndex, setTurnIndex] = useState(0)
  const expression = coverExpressionAt(turnIndex)
  useEffect(() => { setTurnIndex(0) }, [outfit])
  useEffect(() => {
    const timer = setTimeout(() => {
      setTurnIndex((current) => current + 1)
    }, 4600)
    return () => clearTimeout(timer)
  }, [turnIndex, outfit])
  const currentBackground = homeBackground(background)
  const currentCharacter = homeCharacter(outfit, expression)
  const companionDialogue = homeCharacterDialogue(outfit, expression, Math.floor(turnIndex / 4))
  const outfitPose: Record<CoverExpression, OutfitPose> = {
    greeting: 'welcome', curious: 'thoughtful', surprised: 'surprised', celebrate: 'celebrate',
  }
  const [topicCount, setTopicCount] = useState<string>()
  const [pendingMistakes, setPendingMistakes] = useState<number>()
  const [favoriteCount, setFavoriteCount] = useState<number>()
  const [answerInfo, setAnswerInfo] = useState<{ title: string; progress: string }>()
  const [citationPickerOpen, setCitationPickerOpen] = useState(false)
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([])
  const [documentsLoading, setDocumentsLoading] = useState(false)
  const [documentError, setDocumentError] = useState('')
  const [topicSelection, setTopicSelection] = useState<{ start: number; end: number; focus: boolean }>()
  const [topicFocused, setTopicFocused] = useState(false)

  useEffect(() => {
    if (!citationPickerOpen) return
    let active = true
    const cached = api.cachedKnowledgeDocuments()
    if (cached) setDocuments(cached)
    setDocumentsLoading(!cached)
    setDocumentError('')
    api.knowledgeDocuments().then((page) => {
      if (active) { setDocuments(page.items); setDocumentError('') }
    }).catch((problem) => {
      if (active && !cached) setDocumentError(messageForError(problem))
    }).finally(() => { if (active) setDocumentsLoading(false) })
    return () => { active = false }
  }, [citationPickerOpen])

  useEffect(() => {
    let active = true
    api.topics().then((page) => {
      if (active) setTopicCount(`${page.items.length}${page.nextCursor ? '+' : ''}`)
    }).catch(() => {})
    api.mistakes().then((page) => {
      if (active) setPendingMistakes(page.pendingCount)
    }).catch(() => {})
    api.favorites().then((page) => {
      if (active) setFavoriteCount(page.items.length)
    }).catch(() => {})
    void api.knowledgeDocuments().catch(() => {})
    async function loadAnswerProgress() {
      const current = currentAttemptId ? await api.attempt(currentAttemptId).catch(() => undefined) : undefined
      if (current?.purpose === 'LEARNING'
        && (current.status === 'ACTIVE' || current.status === 'PASSED')) {
        if (active) setAnswerInfo({
          title: current.topicTitle,
          progress: `${current.answeredCount}/${current.totalQuestions}`,
        })
        return
      }
      const attempt = (await api.activeAttempts()).items.find((item) => item.purpose === 'LEARNING')
      if (attempt) {
        if (active) setAnswerInfo({ title: attempt.topicTitle, progress: `${attempt.answeredCount}/${attempt.totalQuestions}` })
        return
      }
      const latestRecord = (await api.records()).items[0]
      if (active) setAnswerInfo(latestRecord ? {
        title: latestRecord.topicTitle,
        progress: `${latestRecord.totalQuestions}/${latestRecord.totalQuestions}`,
      } : undefined)
    }
    void loadAnswerProgress().catch(() => {})
    return () => { active = false }
  }, [currentAttemptId])

  function submitTopic() {
    if (generating) return
    const problem = topicInputError(input, { hasDocument: Boolean(selectedDocument) })
    if (problem) onError(problem)
    else onGenerate(input.trim(), selectedDocument?.documentId)
  }

  return <>
    <View className='comic-cover'>
      <View className='cover-companion-zone'>
          <View className={`cover-companion-hitbox cover-expression-${expression}`}
            hoverClass='companion-press'
            onClick={() => setTurnIndex((current) => current + 1)}
          role='button' aria-label={`学习伙伴：${companionDialogue}，点击切换动作表情`} aria-pressed={expression !== 'greeting'}>
            <View key={`${outfit || 'default'}-${expression}`} className='cover-companion-pose'>
              {outfit
                ? <OutfitImage itemId={outfit} pose={outfitPose[expression]} fallback={currentCharacter} className='cover-companion-sheet' coverFit />
                : <Image className='cover-companion-image' src={currentCharacter} mode='aspectFit' aria-hidden />}
            </View>
        </View>
          <View key={`bubble-${outfit || 'default'}-${turnIndex}`} className='cover-companion-bubble'>{companionDialogue}</View>
      </View>
      <View className='cover-scene'>
        <Image className='cover-art' src={currentBackground} mode='widthFix' aria-label='地球在翻开的书上，询问今天想弄懂什么' />
        <View className='cover-earth-dialogue'>
          <Text>今天想弄懂</Text>
          <Text className='cover-emphasis'>什么？</Text>
        </View>
      </View>
    </View>
    <View className='topic-form'>
      {generationProgress}
      <View className={`topic-field${topicFocused ? ' is-focused' : ''}`}>
        {selectedDocument && <View className='citation-selected'>
          <Text className='citation-selected-label'>引用资料</Text>
          <View className='citation-selected-file'>
            <Text className='citation-selected-mark'>✓</Text>
            <Text className='citation-selected-name'>{selectedDocument.filename}</Text>
            <Button className='citation-clear ui-button' hoverClass='row-press' disabled={generating}
              aria-label='移除已选资料' onClick={() => onSelectDocument()}>×</Button>
          </View>
        </View>}
        <View className='topic-input-row'>
          <Textarea className={`topic-input${error ? ' invalid' : ''}`} value={input} maxlength={-1} autoHeight
            focus={topicSelection?.focus ?? false}
            selectionStart={topicSelection?.start ?? -1} selectionEnd={topicSelection?.end ?? -1}
            confirmType='go' placeholder='输入你想弄懂的问题'
            placeholderStyle='color: #60566c' aria-label='学习主题' disabled={generating}
            onInput={(event) => {
              if (!generating) {
                if (topicSelection) setTopicSelection({ start: -1, end: -1, focus: true })
                onEdit(event.detail.value)
              }
            }}
            onLongPress={() => {
              if (input.length) setTopicSelection({ start: 0, end: input.length, focus: true })
            }}
            onFocus={() => setTopicFocused(true)}
            onBlur={() => { setTopicSelection(undefined); setTopicFocused(false) }} onConfirm={submitTopic} />
          <Button className={`citation-picker-button ui-button${selectedDocument ? ' has-document' : ''}`}
            hoverClass='row-press' disabled={generating} aria-label='选择知识库资料'
            onClick={() => setCitationPickerOpen(true)}>＋</Button>
        </View>
      </View>
      {error && <ErrorNote>{error}</ErrorNote>}
      {!/https?:\/\//i.test(input) && topicLength(input) >= 240 && <Text className={`topic-length-note${topicLength(input) > MAX_TOPIC_LENGTH ? ' is-over' : ''}`} aria-live='polite'>
        {topicLength(input)} / {MAX_TOPIC_LENGTH} 字
      </Text>}
      {!generating && <Action onClick={submitTopic}>生成练习</Action>}
    </View>
    <View className='home-ideas'>
      <View className='home-ideas-head'>
        <Text className='home-ideas-title'>还没想好学什么？</Text>
        <Button className='home-ideas-refresh ui-button' hoverClass='row-press' disabled={generating}
          onClick={() => setIdeaPage((page) => (page + 1) % topicIdeas.length)}>换一组 ↻</Button>
      </View>
      <View key={ideaPage} className='home-idea-list'>
        {topicIdeas[ideaPage].map((idea, index) => <Button key={idea} disabled={generating} className={`home-idea ui-button idea-${index}`}
          hoverClass='row-press' onClick={() => { if (!generating) onEdit(idea) }}>{idea}<Text>＋</Text></Button>)}
      </View>
    </View>
    <View className='home-shortcuts'>
      <Button className='home-shortcut home-shortcut-library ui-button' hoverClass='press-offset' onClick={() => onNavigate('questionBank')}>
        <View className='home-shortcut-heading'><Text className='home-shortcut-label'>题库</Text><Text className='home-shortcut-arrow'>›</Text></View>
        <View className='home-shortcut-meta'><Text className='home-shortcut-count'>{topicCount ?? '–'}</Text><Text className='home-shortcut-unit'>组主题</Text></View>
      </Button>
      <Button className='home-shortcut home-shortcut-mistakes ui-button' hoverClass='press-offset' onClick={() => onNavigate('mistakeBook')}>
        <View className='home-shortcut-heading'><Text className='home-shortcut-label'>错题本</Text><Text className='home-shortcut-arrow'>›</Text></View>
        <View className='home-shortcut-meta'><Text className='home-shortcut-count'>{pendingMistakes ?? '–'}</Text><Text className='home-shortcut-unit'>道错题</Text></View>
      </Button>
      <Button className='home-shortcut home-shortcut-favorites ui-button' hoverClass='press-offset' onClick={() => onNavigate('favorites')}>
        <View className='home-shortcut-heading'><Text className='home-shortcut-label'>收藏夹</Text><Text className='home-shortcut-arrow'>›</Text></View>
        <View className='home-shortcut-meta'><Text className='home-shortcut-count'>{favoriteCount ?? '–'}</Text><Text className='home-shortcut-unit'>道收藏</Text></View>
      </Button>
      <Button className='home-shortcut home-shortcut-answer ui-button' hoverClass='press-offset' onClick={() => onNavigate('answer')}>
        <View className='home-shortcut-heading'><Text className='home-shortcut-label'>答题</Text><Text className='home-shortcut-arrow'>›</Text></View>
        {answerInfo && <View className='home-shortcut-meta home-shortcut-answer-meta'><Text className='home-shortcut-answer-progress'>{answerInfo.title}</Text><Text className='home-shortcut-answer-count'>{answerInfo.progress}</Text></View>}
      </Button>
    </View>
    {citationPickerOpen && <Sheet title='选择知识库资料' onClose={() => setCitationPickerOpen(false)}>
      {documentsLoading && <Text className='body-copy'>正在加载资料…</Text>}
      {documentError && <ErrorNote>{documentError}</ErrorNote>}
      {!documentsLoading && !documentError && !documents.some((document) => document.status === 'READY')
        && <View className='citation-empty'><Text className='body-copy'>还没有处理完成的资料。</Text>
          <Button className='citation-library-link ui-button' hoverClass='row-press' onClick={() => {
            setCitationPickerOpen(false); onNavigate('knowledgeLibrary')
          }}>前往知识库上传 ›</Button>
        </View>}
      {documents.filter((document) => document.status === 'READY').map((document) => <ComicRow
        key={document.documentId} onClick={() => {
          onSelectDocument(document); setCitationPickerOpen(false)
        }} secondary='引用后，题目只根据这份资料生成'>
        {document.filename}
      </ComicRow>)}
      {documents.some((document) => document.status !== 'READY') && <Text className='citation-processing-note'>处理中或失败的资料暂不可引用。</Text>}
    </Sheet>}
  </>
}
