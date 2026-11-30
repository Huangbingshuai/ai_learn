import { Button, Text, View } from '@tarojs/components'
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { messageForError } from '../api/request'
import type { Topic } from '../api/types'
import { Action, ComicRow, ErrorNote, LoadingPanel, Pagination, Sheet, StatusPanel } from '../components/comic'

export function QuestionBankScreen({ onTopic, onRedo, onHome, onViewPrompt }: {
  onTopic: (topic: Topic) => void
  onRedo: (topic: Topic) => void
  onHome: () => void
  onViewPrompt: (prompt: string) => void
}) {
  const [topicPages, setTopicPages] = useState<Topic[][]>([])
  const [pageCursors, setPageCursors] = useState<(string | null)[]>([])
  const [pageIndex, setPageIndex] = useState(0)
  const [loading, setLoading] = useState(true)
  const [loadingPage, setLoadingPage] = useState(false)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [selectionMode, setSelectionMode] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState<Set<string>>(() => new Set())
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false)
  const [redoPickerOpen, setRedoPickerOpen] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const topics = topicPages[pageIndex] ?? []
  const allLoadedTopics = topicPages.flat()
  const deletableTopics = allLoadedTopics.filter((topic) => topic.canDelete)
  const pageDeletableTopics = topics.filter((topic) => topic.canDelete)
  const selectedTopics = deletableTopics.filter((topic) => selectedKeys.has(topic.quizId))
  const allPageSelected = pageDeletableTopics.length > 0
    && pageDeletableTopics.every((topic) => selectedKeys.has(topic.quizId))
  const hasNextPage = pageIndex + 1 < topicPages.length || Boolean(pageCursors[pageIndex])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    setTopicPages([])
    setPageCursors([])
    setPageIndex(0)
    setSelectedKeys(new Set())
    setSelectionMode(false)
    api.topics().then((page) => {
      if (!active) return
      setTopicPages([page.items])
      setPageCursors([page.nextCursor ?? null])
    }).catch((problem) => {
      if (active) setError(messageForError(problem))
    }).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [reload])

  async function goToNextPage() {
    if (loadingPage || deleting) return
    if (pageIndex + 1 < topicPages.length) {
      setPageIndex((current) => current + 1)
      return
    }
    const cursor = pageCursors[pageIndex]
    if (!cursor) return
    setLoadingPage(true)
    setError('')
    try {
      const page = await api.topics(cursor)
      setTopicPages((previous) => [...previous, page.items])
      setPageCursors((previous) => [...previous, page.nextCursor ?? null])
      setPageIndex((current) => current + 1)
    } catch (problem) {
      setError(messageForError(problem))
    } finally {
      setLoadingPage(false)
    }
  }

  function goToPreviousPage() {
    if (!deleting && pageIndex > 0) setPageIndex((current) => current - 1)
  }

  function toggleSelection(topic: Topic) {
    if (!topic.canDelete || deleting) return
    setSelectedKeys((previous) => {
      const next = new Set(previous)
      if (next.has(topic.quizId)) next.delete(topic.quizId)
      else next.add(topic.quizId)
      return next
    })
  }

  function toggleSelectAll() {
    if (deleting) return
    const pageKeys = pageDeletableTopics.map((topic) => topic.quizId)
    setSelectedKeys((previous) => {
      const next = new Set(previous)
      pageKeys.forEach((key) => allPageSelected ? next.delete(key) : next.add(key))
      return next
    })
  }

  function toggleSelectionMode() {
    if (deleting) return
    if (selectionMode) setSelectedKeys(new Set())
    setSelectionMode((previous) => !previous)
  }

  async function deleteSelectedTopics() {
    if (!selectedTopics.length || deleting) return
    setDeleting(true)
    setError('')
    try {
      const topicsToDelete = [...new Map(selectedTopics.map((topic) => [topic.topicKey, topic])).values()]
      const results = await Promise.allSettled(topicsToDelete.map((topic) => api.deleteTopic(topic.topicKey)))
      const succeededKeys = new Set(topicsToDelete.filter((_, index) => results[index].status === 'fulfilled').map((topic) => topic.topicKey))
      const failedKeys = new Set(topicsToDelete.filter((_, index) => results[index].status === 'rejected').map((topic) => topic.topicKey))
      const nextPages = topicPages.map((page) => page.filter((topic) => !succeededKeys.has(topic.topicKey)))
      setTopicPages(nextPages)
      if (!nextPages[pageIndex]?.length) {
        const nearestPage = nextPages.findIndex((page) => page.length > 0)
        setPageIndex(nearestPage < 0 ? 0 : nearestPage)
      }
      setSelectedKeys(new Set(selectedTopics.filter((topic) => failedKeys.has(topic.topicKey)).map((topic) => topic.quizId)))
      setConfirmDeleteOpen(false)
      if (failedKeys.size) {
        setError(`已删除 ${succeededKeys.size} 个，${failedKeys.size} 个删除失败；失败项仍保留，可重新选择后重试。`)
      } else {
        setSelectionMode(false)
      }
    } catch (problem) {
      setError(messageForError(problem))
    } finally {
      setDeleting(false)
    }
  }

  function redoSelectedTopics() {
    if (!selectedTopics.length || deleting) return
    if (selectedTopics.length === 1) onRedo(selectedTopics[0])
    else setRedoPickerOpen(true)
  }

  return <>
    {!loading && deletableTopics.length > 0 && <View className='library-intro'>
      {selectionMode ? <View className='topic-selection-toolbar'>
        <Button className='topic-selection-action cancel-action ui-button' hoverClass='row-press' disabled={deleting}
          onClick={toggleSelectionMode}>取消选择</Button>
        <Button className={`topic-selection-action select-all ui-button${allPageSelected ? ' selected' : ''}`} hoverClass='row-press' disabled={!pageDeletableTopics.length || deleting}
          onClick={toggleSelectAll}>
          <View className='topic-selection-check' aria-hidden>{allPageSelected ? '✓' : ''}</View>
          {allPageSelected ? '取消全选' : '全选'}
        </Button>
        <Button className='topic-selection-action delete-action ui-button' hoverClass='row-press'
          disabled={!selectedTopics.length || deleting} onClick={() => setConfirmDeleteOpen(true)}>删除</Button>
        <Button className='topic-selection-action redo-action ui-button' hoverClass='row-press'
          disabled={!selectedTopics.length || deleting} onClick={redoSelectedTopics}>重新做题</Button>
      </View> : <Button className='topic-selection-toggle ui-button'
        hoverClass='row-press' aria-pressed={selectionMode} onClick={toggleSelectionMode}>选择</Button>}
    </View>}
    {error && <ErrorNote>{error}</ErrorNote>}
    {loading ? <LoadingPanel />
      : topics.length === 0 && allLoadedTopics.length === 0 && !pageCursors.some(Boolean) ? <StatusPanel title='题库空空的'>
      <View className='empty-actions'>
        <Action onClick={onHome}>去学习</Action>
      </View>
    </StatusPanel> : <View className='topic-library-list'>
      {topics.map((topic, index) => {
        const date = new Date(topic.createdAt).toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
        const time = new Date(topic.createdAt).toLocaleTimeString('zh-CN', {
          hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
        })
        const previousDate = index > 0
          ? new Date(topics[index - 1].createdAt).toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
          : null
        return <View className='topic-library-entry' key={topic.quizId}>
        {date !== previousDate && <Text className='topic-date-divider'>{date}</Text>}
        <View className='topic-library-row'>
        <View className={`topic topic-library-card user-topic${selectedKeys.has(topic.quizId) ? ' is-selected' : ''}`}>
          <Button className='topic-library-main ui-button' hoverClass='press-offset'
            aria-pressed={selectionMode ? selectedKeys.has(topic.quizId) : undefined}
            onClick={() => selectionMode ? toggleSelection(topic) : onTopic(topic)}>
            {selectionMode && topic.canDelete && <Text className={`topic-select-mark${selectedKeys.has(topic.quizId) ? ' checked' : ''}`} aria-hidden>
              {selectedKeys.has(topic.quizId) ? '✓' : ''}
            </Text>}
            <View className='topic-library-copy'>
              <Text className='topic-title'>{topic.title}</Text>
              <Text className='topic-created-date'>{time} · {topic.totalQuestions ?? 0} 题</Text>
              {topic.attemptId && typeof topic.answeredCount === 'number'
                && typeof topic.totalQuestions === 'number'
                && <Text className='topic-progress'>{topic.attemptStatus === 'PASSED' ? '已完成' : '已答'} {topic.answeredCount}/{topic.totalQuestions} 题</Text>}
            </View>
            <Text className='mistake-topic-arrow' aria-hidden>›</Text>
          </Button>
          {topic.originalInput && <View className='topic-original-row'>
            <Text className='topic-original-input'>提问：{topic.originalInput}</Text>
            <Button className='topic-prompt-view ui-button' hoverClass='row-press'
              onClick={() => { if (topic.originalInput) onViewPrompt(topic.originalInput) }}>查看</Button>
          </View>}
        </View>
        </View>
        </View>
      })}
      {(topicPages.length > 1 || hasNextPage) && <Pagination page={pageIndex + 1} hasPrevious={pageIndex > 0}
        hasNext={hasNextPage} loading={loadingPage || deleting} onPrevious={goToPreviousPage}
        onNext={() => { void goToNextPage() }} />}
    </View>}
    {error && !loading && <Action secondary onClick={() => setReload((value) => value + 1)}>重新加载</Action>}
    {redoPickerOpen && <Sheet title='重新做题' onClose={() => setRedoPickerOpen(false)}>
      <View className='topic-redo-list'>
        {selectedTopics.map((topic) => <ComicRow key={topic.quizId} onClick={() => {
          setRedoPickerOpen(false)
          onRedo(topic)
        }}>{topic.title}</ComicRow>)}
      </View>
    </Sheet>}
    {confirmDeleteOpen && <Sheet title={`删除 ${selectedTopics.length} 条题库记录？`} onClose={() => { if (!deleting) setConfirmDeleteOpen(false) }}>
      <Text className='body-copy'>选中的题库记录将被移除，已有答题记录会保留。</Text>
      <View className='topic-delete-actions'>
        <Action secondary disabled={deleting} onClick={() => setConfirmDeleteOpen(false)}>先保留</Action>
        <Action disabled={deleting} onClick={() => { void deleteSelectedTopics() }}>{deleting ? '正在删除…' : '确认删除'}</Action>
      </View>
    </Sheet>}
  </>
}
