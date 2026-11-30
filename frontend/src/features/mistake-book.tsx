import { Button, Text, View } from '@tarojs/components'
import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { messageForError } from '../api/request'
import type { MistakePage } from '../api/types'
import { Action, ErrorNote, LoadingPanel, Pagination, StatusPanel } from '../components/comic'
import { formatDateDivider, formatTimeOnly } from './flow'
import {
  appendMistakePage,
  groupMistakesByTopic,
  mistakeBookViewState,
  type MistakeBookState,
} from './mistakes'

const PAGE_SIZE = 20

export function MistakeBookScreen({ state, onState, onOpen, onHome, onQuestionBank }: {
  state: MistakeBookState
  onState: (update: (previous: MistakeBookState) => MistakeBookState) => void
  onOpen: (fingerprints: string[]) => void
  onHome: () => void
  onQuestionBank: () => void
}) {
  const [loading, setLoading] = useState(!state.loaded)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [pageIndex, setPageIndex] = useState(0)
  const requestId = useRef(0)

  useEffect(() => {
    if (state.loaded) return
    const currentRequest = ++requestId.current
    let active = true
    setLoading(true)
    setError('')
    async function loadAll() {
      let cursor: string | undefined
      let combined: MistakePage | undefined
      do {
        const page = await api.mistakes(undefined, undefined, cursor)
        combined = combined ? { ...page, items: [...combined.items, ...page.items] } : page
        cursor = page.nextCursor ?? undefined
      } while (cursor && active)
      return combined
    }
    loadAll().then((page) => {
      if (!page || !active || requestId.current !== currentRequest) return
      onState((previous) => appendMistakePage(previous, page, false))
    }).catch((problem) => {
      if (active && requestId.current === currentRequest) setError(messageForError(problem))
    }).finally(() => {
      if (active && requestId.current === currentRequest) setLoading(false)
    })
    return () => { active = false }
  }, [onState, reload, state.loaded])

  const viewState = mistakeBookViewState(state, loading, error)
  if (viewState === 'loading') return <LoadingPanel />
  if (viewState === 'error') return <StatusPanel title='暂时无法查看错题本'>
    <ErrorNote>{error}</ErrorNote>
    <Action onClick={() => setReload((value) => value + 1)}>重新加载</Action>
  </StatusPanel>
  if (viewState === 'empty') return <StatusPanel title='还没有错题'>
    <View className='empty-actions empty-actions-split'>
      <Action secondary onClick={onQuestionBank}>去题库</Action>
      <Action onClick={onHome}>去学习</Action>
    </View>
  </StatusPanel>

  const groups = groupMistakesByTopic(state.items)
  const pageCount = Math.ceil(groups.length / PAGE_SIZE)
  const currentPage = Math.min(pageIndex, pageCount - 1)
  const pageGroups = groups.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE)

  return <>
    <View className='topic-library-list'>
      {pageGroups.map((group, index) => {
        const date = formatDateDivider(group.questionCreatedAt)
        const previousDate = index > 0 ? formatDateDivider(pageGroups[index - 1].questionCreatedAt) : null
        return <View className='topic-library-entry' key={`${group.topicKey}-${group.questionCreatedAt ?? 'unknown'}`}>
          {date !== previousDate && <Text className='topic-date-divider'>{date}</Text>}
          <Button className='mistake-topic-card ui-button' hoverClass='press-offset'
            onClick={() => onOpen(group.items.map((item) => item.fingerprint))}>
            <View className='mistake-topic-copy'>
              <Text className='mistake-topic-title'>{group.title}</Text>
              <Text className='mistake-topic-created-time'>{formatTimeOnly(group.questionCreatedAt)}</Text>
            </View>
            <Text className='mistake-topic-badge'>{group.items.length} 道错题</Text>
            <Text className='mistake-topic-arrow'>›</Text>
          </Button>
        </View>
      })}
    </View>
    {error && <ErrorNote>{error}</ErrorNote>}
    {pageCount > 1 && <Pagination page={currentPage + 1} hasPrevious={currentPage > 0}
      hasNext={currentPage + 1 < pageCount} onPrevious={() => setPageIndex((value) => Math.max(0, value - 1))}
      onNext={() => setPageIndex((value) => Math.min(pageCount - 1, value + 1))} />}
  </>
}
