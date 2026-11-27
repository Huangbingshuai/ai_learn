import { Button, Image, Input, Text, View } from '@tarojs/components'
import { useContext, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { api } from '../api/client'
import { BackgroundContext, OutfitContext, OutfitImage, type OutfitPose } from './outfits'
import { homeBackground, homeCharacter } from './home-cover'
import { coverExpressionAt, homeCharacterDialogue, type CoverExpression } from './home-cover-key'
import { Action, ErrorNote } from '../components/comic'
import { topicInputError } from './flow'
import { topicIdeas } from './topic-ideas'

export function HomeScreen({
  input, error, generating, generationProgress, currentAttemptId, onEdit, onError, onGenerate, onNavigate,
}: {
  input: string
  error: string
  generating: boolean
  generationProgress?: ReactNode
  currentAttemptId?: string
  onEdit: (input: string) => void
  onError: (message: string) => void
  onGenerate: (topic: string) => void
  onNavigate: (destination: 'questionBank' | 'mistakeBook' | 'favorites' | 'answer') => void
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
    const problem = topicInputError(input)
    if (problem) onError(problem)
    else onGenerate(input.trim())
  }

  return <>
    <View className='comic-cover'>
      <View className='cover-companion-zone'>
          <View className={`cover-companion-hitbox cover-expression-${expression}`}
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
      <View className='topic-field'>
        <Input className={`topic-input${error ? ' invalid' : ''}`} type='text' value={input} maxlength={-1}
          confirmType='go' placeholder='输入你想弄懂的问题'
          placeholderStyle='color: #60566c' aria-label='学习主题' disabled={generating}
          onInput={(event) => { if (!generating) onEdit(event.detail.value) }} onConfirm={submitTopic} />
      </View>
      {error && <ErrorNote>{error}</ErrorNote>}
      {!generating && <Action onClick={submitTopic}>生成练习</Action>}
    </View>
    <View className='home-ideas'>
      <View className='home-ideas-head'>
        <Text className='home-ideas-title'>还没想好学什么？</Text>
        <Button className='home-ideas-refresh ui-button' hoverClass='none' disabled={generating}
          onClick={() => setIdeaPage((page) => (page + 1) % topicIdeas.length)}>换一组 ↻</Button>
      </View>
      <View className='home-idea-list'>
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
  </>
}
