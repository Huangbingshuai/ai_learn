import { Button, RootPortal, ScrollView, Text, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useEffect, useRef, useState } from 'react'
import type { PropsWithChildren, ReactNode } from 'react'
import type { Evidence } from '../api/types'
import { TAB_DESTINATIONS } from '../features/mistakes'
import { evidenceCaption, evidenceLinkLabel, videoEvidenceLink } from '../features/flow'

type ActionProps = {
  children: ReactNode
  onClick: () => void
  secondary?: boolean
  disabled?: boolean
}

export function Action({ children, onClick, secondary = false, disabled = false }: ActionProps) {
  return <Button
    className={`action ui-button${secondary ? ' secondary' : ''}${disabled ? ' is-disabled' : ''}`}
    disabled={disabled}
    hoverClass={disabled ? 'none' : 'press-offset'}
    onClick={onClick}
  >
    <Text className='action-label'>{children}</Text>
    <View className='action-pattern' aria-hidden />
    <View className='action-arrow' aria-hidden />
  </Button>
}

export function PlatformPortal({ children }: PropsWithChildren) {
  return __QINGZHI_BROWSER_PREVIEW__ ? <>{children}</> : <RootPortal>{children}</RootPortal>
}

export function Pagination({ page, hasPrevious, hasNext, loading = false, onPrevious, onNext }: {
  page: number
  hasPrevious: boolean
  hasNext: boolean
  loading?: boolean
  onPrevious: () => void
  onNext: () => void
}) {
  const previousDisabled = !hasPrevious || loading
  const nextDisabled = !hasNext || loading
  return <View className='topic-pagination'>
    <Button className={`topic-page-button ui-button${previousDisabled ? ' is-disabled' : ''}`}
      hoverClass={previousDisabled ? 'none' : 'press-offset'}
      aria-disabled={previousDisabled} onClick={onPrevious}><Text>上一页</Text></Button>
    <Text className='topic-page-index'>第 {page} 页</Text>
    <Button className={`topic-page-button ui-button${nextDisabled ? ' is-disabled' : ''}`}
      hoverClass={nextDisabled ? 'none' : 'press-offset'}
      aria-disabled={nextDisabled} onClick={onNext}><Text>{loading ? '加载中…' : '下一页'}</Text></Button>
  </View>
}

export function Tape({ children, tone = '' }: PropsWithChildren<{ tone?: 'yellow' | 'paper' | 'mint' | '' }>) {
  return <Text className={`tape ${tone}`}>{children}</Text>
}

export function ComicRow({ children, secondary, mint, onClick }: PropsWithChildren<{
  secondary?: string
  mint?: boolean
  onClick: () => void
}>) {
  return <Button className={`comic-row ui-button${mint ? ' mint' : ''}`} hoverClass='row-press' onClick={onClick}>
    <View className='comic-row-copy'>
      <Text>{children}</Text>
      {secondary && <Text className='row-subtitle'>{secondary}</Text>}
    </View>
    <Tape tone='mint'>›</Tape>
  </Button>
}

export function StatusPanel({ title, children }: PropsWithChildren<{ title: string }>) {
  return <View className='empty-panel'>
    <Text className='h1'>{title}</Text>
    {children}
  </View>
}

export function LoadingPanel({ compact = false }: { compact?: boolean }) {
  return <View className={`loading-panel${compact ? ' loading-panel-compact' : ''}`}
    aria-role='status' aria-label='页面正在加载' aria-live='polite'>
    <View className='loading-illustration' aria-hidden>
      <View className='loading-book'>
        <View className='loading-book-page loading-book-page-left'><View className='loading-book-line' /><View className='loading-book-line short' /></View>
        <View className='loading-book-page loading-book-page-right'><View className='loading-book-line' /><View className='loading-book-line short' /></View>
        <View className='loading-book-spine' />
      </View>
      <View className='loading-book-shadow' />
      <View className='loading-dots'><View className='loading-dot' /><View className='loading-dot' /><View className='loading-dot' /></View>
    </View>
  </View>
}

export type QuestionJumpItem = { questionId: string; index: number; isCorrect?: boolean; isAnswered?: boolean }

export function QuestionNumberPicker({ items, currentQuestionId, onSelect, onOpenChange }: {
  items: QuestionJumpItem[]
  currentQuestionId: string
  onSelect: (index: number) => void
  onOpenChange?: (open: boolean) => void
}) {
  const [open, setOpen] = useState(false)
  const [closing, setClosing] = useState(false)
  const closeTimer = useRef<ReturnType<typeof setTimeout>>()
  useEffect(() => () => {
    if (closeTimer.current) clearTimeout(closeTimer.current)
  }, [])
  const current = items.find((item) => item.questionId === currentQuestionId)
  if (!current || items.length === 0) return null
  const layout = getWindowLayout()
  const tabsOffset = layout.tabHeight + layout.safeBottom

  function showPicker() {
    if (closeTimer.current) clearTimeout(closeTimer.current)
    closeTimer.current = undefined
    setClosing(false)
    setOpen(true)
    onOpenChange?.(true)
  }

  function hidePicker(afterClose?: () => void) {
    if (!open || closing) return
    setClosing(true)
    closeTimer.current = setTimeout(() => {
      setOpen(false)
      setClosing(false)
      closeTimer.current = undefined
      onOpenChange?.(false)
      afterClose?.()
    }, 150)
  }

  return <>
    <Button className='question-jump-trigger ui-button' hoverClass='press-offset'
      aria-haspopup='dialog' aria-expanded={open} aria-label={`题目 ${current.index + 1}，共 ${items.length} 题，点击选择题号`}
      onClick={() => { if (open) hidePicker(); else showPicker() }}>
      <Text className='question-jump-number'>{String(current.index + 1).padStart(2, '0')}</Text>
      <Text className='question-jump-total'>/ {items.length}</Text>
      <Text className='question-jump-chevron' aria-hidden>⌄</Text>
    </Button>
    {open && <PlatformPortal>
      <View className={`question-number-picker-scrim${closing ? ' is-closing' : ''}`} style={{ bottom: `${tabsOffset}px` }}
        onClick={() => hidePicker()} />
      <View id='question-number-picker-panel' className={`question-number-picker-panel${closing ? ' is-closing' : ''}`}
        style={{ bottom: `${tabsOffset + 8}px`, maxHeight: `calc(100vh - ${tabsOffset + 112}px)` }} aria-label='题目切换'>
      <View className='question-number-picker-header'>
        <Text className='question-number-picker-title'>跳转到题目</Text>
        <Button className='question-number-picker-close ui-button' hoverClass='row-press'
          aria-label='收起题号列表' onClick={() => hidePicker()}>×</Button>
      </View>
      <View className='question-number-grid' aria-label='题号列表'>
        {items.map((item) => {
          const isCurrent = item.questionId === currentQuestionId
          const answered = item.isAnswered ?? item.isCorrect !== undefined
          const state = isCurrent ? 'current' : !answered ? 'unanswered' : item.isCorrect ? 'correct' : 'wrong'
          const stateLabel = isCurrent ? '当前题' : !answered ? '待作答' : item.isCorrect ? '答对' : '答错'
          // Keep each status visible on WeChat's native Button as well as in CSS.
          // Some base button styles can suppress class-based borders/backgrounds.
          const stateStyle = isCurrent
            ? { border: '1px solid #c99523', backgroundColor: '#fff0c2', boxShadow: '1px 2px #24203b1a', color: '#302044' }
            : !answered
              ? { border: '1px solid #bdb4c1', backgroundColor: '#fffdf8', boxShadow: '1px 2px #24203b1a', color: '#6a6071' }
              : item.isCorrect
                ? { border: '1px solid #6ebaa7', backgroundColor: '#e2f5ef', boxShadow: '1px 2px #24203b1a', color: '#302044' }
                : { border: '1px solid #d88b97', backgroundColor: '#fff0f1', boxShadow: '1px 2px #24203b1a', color: '#302044' }
          return <Button key={item.questionId}
            className={`question-number-cell ui-button ${state}`}
            style={stateStyle}
            hoverClass='press-offset' aria-pressed={isCurrent}
            aria-label={`第 ${item.index + 1} 题，${stateLabel}`}
            onClick={() => {
              hidePicker(() => { if (!isCurrent) onSelect(item.index) })
            }}>
            {String(item.index + 1).padStart(2, '0')}
          </Button>
        })}
      </View>
      <View className='question-number-legend' aria-label='题目状态说明'>
        <View className='question-number-legend-item'><View className='question-number-dot correct' /><Text>答对</Text></View>
        <View className='question-number-legend-item'><View className='question-number-dot wrong' /><Text>答错</Text></View>
        <View className='question-number-legend-item'><View className='question-number-dot unanswered' /><Text>待作答</Text></View>
        <View className='question-number-legend-item'><View className='question-number-dot current' style={{ borderColor: '#c99523', backgroundColor: '#fff0c2' }} /><Text>当前题</Text></View>
      </View>
      </View>
    </PlatformPortal>}
  </>
}

export function ErrorNote({ children }: PropsWithChildren) {
  return <Text className='field-error' aria-live='polite'>{children}</Text>
}

export function EvidenceSheet({ evidence, onClose }: { evidence: Evidence[]; onClose: () => void }) {
  async function copyLink(url: string) {
    try {
      await Taro.setClipboardData({ data: url })
    } catch {
      void Taro.showToast({ title: '暂时无法复制，请再试。', icon: 'none' })
    }
  }

  return <Sheet title='题目依据' onClose={onClose}>
    {evidence.map((item) => {
      const sourceUrl = item.sourceUrl
      return <View className='evidence-item' key={item.evidenceId}>
      <Text className='h3'>{item.sourceTitle}</Text>
      <Text className='source-caption'>{evidenceCaption(item.sourceType, item.location, item.sourceOrganization)}</Text>
      <Text className='source-quote' userSelect>{item.text}</Text>
      {item.sourceType === 'webpage' && sourceUrl && <Text className='source-url' userSelect>{sourceUrl}</Text>}
      {sourceUrl && <Button className='source-link ui-button' hoverClass='row-press' onClick={() => {
        const link = videoEvidenceLink(item.sourceType, sourceUrl, item.startTime)
        void copyLink(link)
      }}>
        {evidenceLinkLabel(item.sourceType)}
      </Button>}
    </View>
    })}
  </Sheet>
}

export function Sheet({ title, onClose, children, scrollable = true, placement = 'center' }: PropsWithChildren<{
  title: string
  onClose: () => void
  scrollable?: boolean
  placement?: 'center' | 'bottom'
}>) {
  const [closing, setClosing] = useState(false)
  const closeStarted = useRef(false)
  function close() {
    if (closeStarted.current) return
    closeStarted.current = true
    setClosing(true)
    setTimeout(onClose, 140)
  }
  const { windowWidth, windowHeight, screenHeight, statusBarHeight = 0, safeArea } = Taro.getWindowInfo()
  const menu = Taro.getMenuButtonBoundingClientRect()
  const scale = windowWidth / 375
  const safeTop = Math.max(menu.bottom + 8 * scale, statusBarHeight + 53 * scale)
  const safeBottom = safeArea ? Math.max(0, screenHeight - safeArea.bottom) : 0
  const maxHeight = Math.max(240, windowHeight - safeTop - safeBottom - 12 * scale)
  const contentMaxHeight = Math.max(120, maxHeight - 108 * scale)
  const bottomPlacement = placement === 'bottom'
  return <View className={`sheet-overlay${bottomPlacement ? ' sheet-overlay-bottom' : ''}`} style={{
      paddingTop: `${safeTop}px`,
      paddingBottom: bottomPlacement ? '0px' : `${safeBottom + 6 * scale}px`,
    }}>
      <View className={`sheet-mask${closing ? ' is-closing' : ''}`} onClick={close} />
      <View className={`sheet${bottomPlacement ? ' sheet-bottom' : ''}${closing ? ' is-closing' : ''}`}
        style={{ maxHeight: `${maxHeight}px`, ...(bottomPlacement ? { paddingBottom: `${safeBottom + 16 * scale}px` } : {}) }}
        aria-role='dialog' aria-label={title}>
        {bottomPlacement && <View className='sheet-grabber' aria-hidden />}
        <View className='sheet-header'>
          <Text className='h2'>{title}</Text>
          <Button className='sheet-close ui-button' hoverClass='row-press' aria-label='关闭' onClick={close}>×</Button>
        </View>
        {scrollable
          ? <ScrollView className='sheet-content' style={{ maxHeight: `${contentMaxHeight}px` }} scrollY>{children}</ScrollView>
          : <View className='sheet-content sheet-content-static'>{children}</View>}
      </View>
    </View>
}

export function getWindowLayout() {
  const { windowWidth, windowHeight, screenHeight, statusBarHeight = 0, safeArea } = Taro.getWindowInfo()
  const browserPreview = __QINGZHI_BROWSER_PREVIEW__
  const width = browserPreview ? Math.min(windowWidth, 375) : windowWidth
  const height = browserPreview ? Math.min(windowHeight, 920) : windowHeight
  const scale = width / 375
  const previewStatusBarHeight = 44 * scale
  const actualStatusBarHeight = browserPreview ? previewStatusBarHeight : statusBarHeight
  const menu = browserPreview ? { width: 0, bottom: 0, top: 0, left: width } : Taro.getMenuButtonBoundingClientRect()
  const menuAvailable = menu.width > 0 && menu.bottom > menu.top
  const headerHeight = Math.max(actualStatusBarHeight + 53 * scale, menuAvailable ? menu.bottom + 5 * scale : 0)
  return {
    windowHeight: height,
    headerHeight,
    headerRight: browserPreview ? 94 * scale : menuAvailable ? Math.max(windowWidth - menu.left + 8 * scale, 17 * scale) : 17 * scale,
    statusBarHeight: actualStatusBarHeight,
    safeBottom: browserPreview ? 25 * scale : safeArea ? Math.max(0, screenHeight - safeArea.bottom) : 0,
    tabHeight: 50 * scale,
    screenInset: 17 * scale,
  }
}

export function Header({ title, layout, onBack }: {
  title: string
  layout: ReturnType<typeof getWindowLayout>
  onBack?: () => void
}) {
  return <View className='device-header' style={{
    height: `${layout.headerHeight}px`,
    paddingTop: `${layout.statusBarHeight}px`,
    paddingRight: `${layout.headerRight}px`,
  }}>
    {onBack && <Button className='back ui-button' hoverClass='row-press' aria-label='返回' onClick={onBack}>‹</Button>}
    {title === '轻知闯关' ? (
      <View className='home-brand'>
        <View className='brand-main'><Text className='brand-letter brand-light'>轻</Text><Text className='brand-letter brand-know'>知</Text></View>
        <Text className='brand-tag'>闯关</Text>
      </View>
    ) : (
      <Text key={title} className='screen-title'>{title}</Text>
    )}
  </View>
}

export function Tabs({ current, safeBottom, onNavigate }: {
  current: typeof TAB_DESTINATIONS[number]['key']
  safeBottom: number
  onNavigate: (next: typeof TAB_DESTINATIONS[number]['key']) => void
}) {
  return <View className='tabs' style={{ paddingBottom: `${safeBottom}px` }}>
    {TAB_DESTINATIONS.map(({ key, label }) => <Button key={key}
      className='tab ui-button' hoverClass='row-press' aria-pressed={current === key} onClick={() => onNavigate(key)}>
      <Text className={current === key ? 'tab-label current' : 'tab-label'}>{label}</Text>
    </Button>)}
  </View>
}
