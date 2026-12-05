import { Button, Text, View } from '@tarojs/components'
import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { messageForError } from '../api/request'
import type { CoinLedgerItem } from '../api/types'
import { Action, ErrorNote, LoadingPanel, Pagination, PlatformPortal, StatusPanel } from '../components/comic'
import { formatDateDivider, formatTimeOnly } from './flow'

type Category = 'all' | 'GAIN' | 'SPEND'

const filters: { id: Category; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'GAIN', label: '获得' },
  { id: 'SPEND', label: '扣除' },
]

function signedAmount(delta: number) {
  return delta > 0 ? `+${delta}` : `−${Math.abs(delta)}`
}

function isAnswerEntry(item: CoinLedgerItem) {
  return item.entryType === 'ANSWER_CORRECT' || item.entryType === 'ANSWER_WRONG'
}

function titleFor(item: CoinLedgerItem) {
  if (!isAnswerEntry(item)) return item.title
  return item.description || '题目名称暂不可用'
}

function descriptionFor(item: CoinLedgerItem) {
  if (item.description) return item.description
  return item.entryType === 'OUTFIT_REDEMPTION' ? '学习伙伴' : '主页背景'
}

export function CoinLedgerScreen() {
  const [category, setCategory] = useState<Category>('all')
  const [pages, setPages] = useState<CoinLedgerItem[][]>([])
  const [pageCursors, setPageCursors] = useState<(string | null)[]>([])
  const [pageIndex, setPageIndex] = useState(0)
  const [pending, setPending] = useState(true)
  const [loadingPage, setLoadingPage] = useState(false)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [selected, setSelected] = useState<CoinLedgerItem>()
  const requestVersion = useRef(0)
  const inFlight = useRef(false)
  const items = pages[pageIndex] ?? []
  const hasNextPage = pageIndex + 1 < pages.length || Boolean(pageCursors[pageIndex])

  useEffect(() => {
    const version = ++requestVersion.current
    let active = true
    inFlight.current = false
    setPending(true)
    setLoadingPage(false)
    setError('')
    setPages([])
    setPageCursors([])
    setPageIndex(0)
    api.coinLedger(undefined, category === 'all' ? undefined : category).then((page) => {
      if (!active || requestVersion.current !== version) return
      setPages([page.items])
      setPageCursors([page.nextCursor ?? null])
    }).catch((problem: unknown) => {
      if (active && requestVersion.current === version) setError(messageForError(problem))
    }).finally(() => {
      if (active && requestVersion.current === version) setPending(false)
    })
    return () => { active = false }
  }, [category, reload])

  async function goToNextPage() {
    if (loadingPage || inFlight.current) return
    if (pageIndex + 1 < pages.length) {
      setPageIndex((current) => current + 1)
      return
    }
    const cursor = pageCursors[pageIndex]
    if (!cursor) return
    const version = requestVersion.current
    inFlight.current = true
    setLoadingPage(true)
    setError('')
    try {
      const page = await api.coinLedger(cursor, category === 'all' ? undefined : category)
      if (requestVersion.current !== version) return
      setPages((previous) => [...previous, page.items])
      setPageCursors((previous) => [...previous, page.nextCursor ?? null])
      setPageIndex((current) => current + 1)
    } catch (problem) {
      if (requestVersion.current === version) setError(messageForError(problem))
    } finally {
      inFlight.current = false
      if (requestVersion.current === version) setLoadingPage(false)
    }
  }

  function goToPreviousPage() {
    if (!loadingPage && pageIndex > 0) setPageIndex((current) => current - 1)
  }

  const groups: { date: string; entries: CoinLedgerItem[] }[] = []
  for (const item of items) {
    const date = formatDateDivider(item.createdAt)
    const lastGroup = groups[groups.length - 1]
    if (lastGroup?.date === date) lastGroup.entries.push(item)
    else groups.push({ date, entries: [item] })
  }

  return <View className='coin-ledger-screen'>
    <View className='coin-ledger-filters' aria-label='筛选金币收支类型'>
      {filters.map((filter) => <Button key={filter.id}
        className={`coin-ledger-filter coin-ledger-filter-${filter.id.toLowerCase()} ui-button${category === filter.id ? ' current' : ''}`}
        hoverClass='press-offset' aria-pressed={category === filter.id}
        onClick={() => { if (category !== filter.id) setCategory(filter.id) }}>{filter.label}</Button>)}
    </View>
    {pending ? <LoadingPanel compact /> : error && !pages.length ? <View className='coin-ledger-error'>
      <ErrorNote>{error}</ErrorNote><Action secondary onClick={() => setReload((value) => value + 1)}>重新加载</Action>
    </View> : items.length ? <View className='coin-ledger-list'>
      {groups.map((group) => <View className='coin-ledger-day-group' key={group.date}>
        <Text className='topic-date-divider'>{group.date}</Text>
        {group.entries.map((item) => <Button key={item.transactionId}
          className='coin-ledger-row ui-button' hoverClass='press-offset' onClick={() => setSelected(item)}>
          <View className={`coin-ledger-icon${item.category === 'SPEND' ? ' is-spend' : ''}`} aria-hidden>
            <View className='coin-ledger-sign' />
          </View>
          <View className='coin-ledger-copy'>
            <Text className='coin-ledger-title'>{titleFor(item)}</Text>
            <Text className='coin-ledger-description'>{formatTimeOnly(item.createdAt)}{isAnswerEntry(item) ? '' : ` · ${descriptionFor(item)}`}</Text>
          </View>
          <View className='coin-ledger-amounts'>
            <Text className={`coin-ledger-amount ${item.category === 'GAIN' ? 'is-gain' : 'is-spend'}`}>{signedAmount(item.coinDelta)}</Text>
            <Text className='coin-ledger-after'>变动后 {item.balanceAfter}</Text>
          </View>
        </Button>)}
      </View>)}
      {error && <View className='coin-ledger-page-error'><ErrorNote>{error}</ErrorNote></View>}
      {(pages.length > 1 || hasNextPage) && <View className='coin-ledger-pagination'><Pagination page={pageIndex + 1} hasPrevious={pageIndex > 0} hasNext={hasNextPage}
        loading={loadingPage} onPrevious={goToPreviousPage} onNext={() => { void goToNextPage() }} /></View>}
    </View> : <StatusPanel title={category === 'all' ? '还没有金币收支记录' : '暂无符合条件的记录'}>
      {category === 'all' ? <Text className='body-copy'>答对新题或兑换商城礼品后，记录会显示在这里。</Text>
        : <Action secondary onClick={() => setCategory('all')}>查看全部记录</Action>}
    </StatusPanel>}
    {selected && <PlatformPortal>
      <View style={{ position: 'fixed', zIndex: 1000, top: 0, right: 0, bottom: 0, left: 0, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <View style={{ position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, backgroundColor: '#24203b88' }} onClick={() => setSelected(undefined)} />
        <View aria-role='dialog' aria-label='变动详情' style={{ position: 'relative', zIndex: 1, boxSizing: 'border-box', width: 'calc(100vw - 32px)', maxWidth: '405px', padding: '16px', border: '1px solid #24203b', borderRadius: '3px 14px', backgroundColor: '#fff9ef', color: '#24203b', boxShadow: '4px 4px #24203b' }}>
          <View style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '12px' }}>
            <Text style={{ fontSize: '21px', fontWeight: '900' }}>变动详情</Text>
            <Button className='ui-button' hoverClass='row-press' aria-label='关闭' onClick={() => setSelected(undefined)} style={{ display: 'flex', width: '34px', height: '34px', alignItems: 'center', justifyContent: 'center', border: '1px solid #24203b', borderRadius: '50%', backgroundColor: '#fffdf8', color: '#24203b', fontSize: '21px', lineHeight: 1 }}>×</Button>
          </View>
          <View style={{ display: 'flex', minHeight: '57px', alignItems: 'center', gap: '9px', marginBottom: '8px', padding: '10px 12px', border: '1px solid #24203b', borderRadius: '4px 12px', backgroundColor: selected.category === 'GAIN' ? '#d7f1e6' : '#fadde5', boxShadow: '2px 2px #24203b', color: selected.category === 'GAIN' ? '#245c51' : '#903235', fontSize: '21px', fontWeight: '950', fontVariantNumeric: 'tabular-nums' }}>
            <View aria-hidden style={{ display: 'flex', width: '24px', height: '24px', alignItems: 'center', justifyContent: 'center', border: '1px solid currentColor', borderRadius: '50%', backgroundColor: '#ffd668', color: '#7c4b13', fontSize: '14px', fontWeight: '900' }}><Text>¥</Text></View>
            <Text>{signedAmount(selected.coinDelta)}</Text><Text>金币</Text>
          </View>
          <View style={{ display: 'flex', minHeight: '42px', alignItems: 'center', justifyContent: 'space-between', gap: '12px', borderBottom: '1px solid #e2d9d0', fontSize: '12px' }}>
            <Text style={{ flex: 'none', color: '#564a60' }}>变动类型</Text><Text style={{ maxWidth: '72%', fontWeight: '800', textAlign: 'right', overflowWrap: 'anywhere' }}>{selected.title}</Text>
          </View>
          {isAnswerEntry(selected) && selected.description
            ? <View style={{ display: 'flex', minHeight: '42px', alignItems: 'center', justifyContent: 'space-between', gap: '12px', borderBottom: '1px solid #e2d9d0', fontSize: '12px' }}><Text style={{ flex: 'none', color: '#564a60' }}>题目名称</Text><Text style={{ maxWidth: '72%', fontWeight: '800', textAlign: 'right', overflowWrap: 'anywhere' }}>{selected.description}</Text></View>
            : selected.description && <View style={{ display: 'flex', minHeight: '42px', alignItems: 'center', justifyContent: 'space-between', gap: '12px', borderBottom: '1px solid #e2d9d0', fontSize: '12px' }}><Text style={{ flex: 'none', color: '#564a60' }}>变动说明</Text><Text style={{ maxWidth: '72%', fontWeight: '800', textAlign: 'right', overflowWrap: 'anywhere' }}>{selected.description}</Text></View>}
          <View style={{ display: 'flex', minHeight: '42px', alignItems: 'center', justifyContent: 'space-between', gap: '12px', borderBottom: '1px solid #e2d9d0', fontSize: '12px' }}><Text style={{ flex: 'none', color: '#564a60' }}>变动时间</Text><Text style={{ maxWidth: '72%', fontWeight: '800', textAlign: 'right' }}>{formatDateDivider(selected.createdAt)} {formatTimeOnly(selected.createdAt)}</Text></View>
          <View style={{ display: 'flex', minHeight: '42px', alignItems: 'center', justifyContent: 'space-between', gap: '12px', fontSize: '12px' }}><Text style={{ flex: 'none', color: '#564a60' }}>变动后余额</Text><Text style={{ maxWidth: '72%', fontWeight: '800', textAlign: 'right' }}>{selected.balanceAfter} 金币</Text></View>
        </View>
      </View>
    </PlatformPortal>}
  </View>
}
