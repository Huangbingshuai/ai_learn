import { Button, Text, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useEffect, useRef, useState } from 'react'
import { api, type ShopItem, type ShopView } from '../api/client'
import { messageForError, RequestError } from '../api/request'
import defaultPortrait from '../assets/student-happy.webp'
import { Action, ErrorNote, Sheet, StatusPanel } from '../components/comic'
import { makeKey } from './flow'
import { OutfitImage } from './outfits'
import { backpackItems, redemptionKey, shouldRetainRedemption, type PendingRedemption } from './shop-state'

const pendingKey = (userId: string, itemId: string, price: number) => `qingzhi.redemption.${userId}.${itemId}.${price}`

export function ShopScreen({ userId, onChanged, onBackpack }: { userId: string; onChanged: () => void; onBackpack: () => void }) {
  const [shop, setShop] = useState<ShopView>()
  const [error, setError] = useState('')
  const [selected, setSelected] = useState<ShopItem>()
  const [filter, setFilter] = useState<'all' | 'owned'>('all')
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    void refresh()
    return () => { mounted.current = false }
  }, [userId])

  async function refresh() {
    try {
      const next = await api.shop()
      if (mounted.current) { setShop(next); setError('') }
    } catch (problem) { if (mounted.current) setError(messageForError(problem)) }
  }

  async function equip(itemId: string | null) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    try {
      await api.equipOutfit(itemId)
      await refresh()
      onChanged()
      void Taro.showToast({ title: '已切换人物', icon: 'none' })
    } catch (problem) { setError(messageForError(problem)) }
    finally { lock.current = false; if (mounted.current) setBusy(false) }
  }

  async function redeem() {
    if (!selected || lock.current) return
    lock.current = true
    setBusy(true)
    const storageKey = pendingKey(userId, selected.id, selected.price)
    try {
      const pending = Taro.getStorageSync<PendingRedemption>(storageKey) || undefined
      const key = redemptionKey(pending, userId, selected.id, selected.price, makeKey)
      Taro.setStorageSync(storageKey, { userId, itemId: selected.id, price: selected.price, key })
      await api.redeemOutfit(selected.id, selected.price, key)
      Taro.removeStorageSync(storageKey)
      if (mounted.current) setSelected(undefined)
      await refresh()
      onChanged()
      void Taro.showToast({ title: '兑换成功，快去使用吧', icon: 'none' })
    } catch (problem) {
      if (problem instanceof RequestError && !shouldRetainRedemption(problem.status)) {
        try { Taro.removeStorageSync(storageKey) } catch { /* Keep the existing key if storage is unavailable. */ }
        await refresh()
      }
      if (mounted.current) setError(problem instanceof RequestError ? messageForError(problem) : '暂时无法保存兑换请求，请稍后再试。')
    } finally { lock.current = false; if (mounted.current) setBusy(false) }
  }

  if (!shop) return <StatusPanel title={error ? '暂时无法打开金币小铺' : '正在打开金币小铺…'}>
    {error && <><ErrorNote>{error}</ErrorNote><Action onClick={() => { void refresh() }}>重新加载</Action></>}
  </StatusPanel>
  const current = shop.items.find(item => item.id === shop.equippedItemId)
  return <>
    <View className='shop-header'><View><Text className='shop-title'>金币小铺 ✳</Text><Text className='shop-caption'>攒下的金币，换一个学习伙伴</Text></View>
      <Text className='shop-balance'>★ {shop.coinBalance}</Text></View>
    {error && <ErrorNote>{error}</ErrorNote>}
    <View className='shop-current'><Text className='tape paper'>正在使用</Text><Text className='shop-current-name'>{current?.name ?? '经典小知'}</Text>
      <Text className='shop-caption'>陪你一起，把好奇变成收获。</Text><Button className='shop-filter-link ui-button' onClick={onBackpack}>打开我的背包 ›</Button>
      <OutfitImage itemId={shop.equippedItemId} pose='welcome' fallback={defaultPortrait} className='shop-current-art' /></View>
    <View className='shop-heading'><Text className='h2'>挑一个喜欢的</Text><Text className='shop-caption'>兑换后永久拥有</Text></View>
    <View className='shop-filters'>{(['all', 'owned'] as const).map(value => <Button key={value} className={`shop-filter ui-button${filter === value ? ' active' : ''}`}
      aria-pressed={filter === value} onClick={() => setFilter(value)}>{value === 'all' ? '全部' : '我的人物'}</Button>)}</View>
    <View className='shop-grid'>
      <View className='shop-card'><View className='shop-art shop-art-default'><Text className='tape paper'>默认人物</Text><OutfitImage itemId={null} pose='welcome' fallback={defaultPortrait} className='shop-card-portrait' /></View>
        <View className='shop-card-body'><Text className='shop-card-name'>经典小知</Text><Text className='shop-caption'>最熟悉的学习搭子</Text><View className='shop-card-bottom'><Text className='shop-price'>免费</Text>
          <Button disabled={busy || shop.equippedItemId === null} className='shop-card-button ui-button' onClick={() => { void equip(null) }}>{shop.equippedItemId === null ? '使用中' : '使用'}</Button></View></View></View>
      {shop.items.filter(item => filter === 'all' || item.owned).map(item => <View className='shop-card' key={item.id}>
        <View className={`shop-art shop-art-${item.id}`}><Text className='tape paper'>{item.owned ? '已拥有' : '人物角色'}</Text><OutfitImage itemId={item.id} pose='welcome' fallback={defaultPortrait} className='shop-card-portrait' /></View>
        <View className='shop-card-body'><Text className='shop-card-name'>{item.name}</Text><Text className='shop-caption'>一起探索新知识</Text><View className='shop-card-bottom'><Text className='shop-price'>★ {item.price}</Text>
          <Button disabled={busy || item.equipped} className='shop-card-button ui-button' onClick={() => item.owned ? void equip(item.id) : setSelected(item)}>{item.equipped ? '使用中' : item.owned ? '使用' : '兑换'}</Button></View></View>
      </View>)}
    </View>
    <Text className='shop-footer'>✦ 人物会出现在学习页面中，随时可以切换。</Text>
    {selected && <Sheet title='兑换这个人物？' onClose={() => { if (!busy) setSelected(undefined) }}>
      <View className='shop-confirm'><OutfitImage itemId={selected.id} pose='welcome' fallback={defaultPortrait} className='shop-confirm-art' />
        <Text className='h2'>{selected.name}</Text><Text className='body-copy'>兑换需要 ★ {selected.price}　当前金币 ★ {shop.coinBalance}</Text>
        <Text className='shop-caption'>{shop.coinBalance < selected.price ? '金币还不够，再去学习积攒一些吧。' : '兑换后永久拥有，可以随时切换使用。'}</Text>
        {error && <ErrorNote>{error}</ErrorNote>}
        <Action disabled={busy || shop.coinBalance < selected.price} onClick={() => { void redeem() }}>{busy ? '兑换中…' : shop.coinBalance < selected.price ? '金币不足' : '确认兑换'}</Action>
        <Action secondary disabled={busy} onClick={() => setSelected(undefined)}>再想想</Action>
      </View>
    </Sheet>}
  </>
}

export function BackpackScreen({ userId, onShop, onChanged }: { userId: string; onShop: () => void; onChanged: () => void }) {
  const [shop, setShop] = useState<ShopView>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    void refresh()
    return () => { mounted.current = false }
  }, [userId])

  async function refresh() {
    try {
      const next = await api.shop()
      if (mounted.current) { setShop(next); setError('') }
    } catch (problem) {
      if (mounted.current) setError(messageForError(problem))
    }
  }

  async function equip(itemId: string | null) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    try {
      await api.equipOutfit(itemId)
      await refresh()
      onChanged()
      void Taro.showToast({ title: itemId ? '已从背包换上人物' : '已切回默认人物', icon: 'none' })
    } catch (problem) {
      setError(messageForError(problem))
    } finally {
      lock.current = false
      if (mounted.current) setBusy(false)
    }
  }

  if (!shop) return <StatusPanel title={error ? '暂时无法打开背包' : '正在打开背包…'}>
    {error && <><ErrorNote>{error}</ErrorNote><Action onClick={() => { void refresh() }}>重新加载</Action></>}
  </StatusPanel>

  const owned = backpackItems(shop.items)
  return <>
    <View className='backpack-heading'>
      <View><Text className='shop-title'>我的背包</Text><Text className='shop-caption'>兑换的人物礼品都收在这里</Text></View>
      <Text className='shop-balance'>★ {shop.coinBalance}</Text>
    </View>
    {error && <ErrorNote>{error}</ErrorNote>}
    <View className='backpack-summary'><Text>我的学习伙伴</Text><Text>{owned.length} 个已兑换</Text></View>
    <View className='shop-grid'>
      <View className='shop-card'>
        <View className='shop-art shop-art-default'><Text className='tape paper'>默认人物</Text><OutfitImage itemId={null} pose='welcome' fallback={defaultPortrait} className='shop-card-portrait' /></View>
        <View className='shop-card-body'><Text className='shop-card-name'>经典小知</Text><Text className='shop-caption'>免费使用的默认人物</Text>
          <View className='shop-card-bottom'><Text className='shop-price'>免费</Text><Button disabled={busy || shop.equippedItemId === null} className='shop-card-button ui-button'
            onClick={() => { void equip(null) }}>{shop.equippedItemId === null ? '使用中' : '切回默认'}</Button></View></View>
      </View>
      {owned.map(item => <View className='shop-card' key={item.id}>
        <View className={`shop-art shop-art-${item.id}`}><Text className='tape paper'>已入背包</Text>
          <OutfitImage itemId={item.id} pose='welcome' fallback={defaultPortrait} className='shop-card-portrait' /></View>
        <View className='shop-card-body'><Text className='shop-card-name'>{item.name}</Text><Text className='shop-caption'>兑换礼品 · 永久拥有</Text>
          <View className='shop-card-bottom'><Text className='shop-price'>★ {item.price}</Text><Button disabled={busy || item.equipped} className='shop-card-button ui-button'
            onClick={() => { void equip(item.id) }}>{item.equipped ? '使用中' : '使用'}</Button></View></View>
      </View>)}
    </View>
    {!owned.length && <StatusPanel title='背包还空着'><Text className='shop-caption'>去金币小铺兑换一个学习伙伴吧。</Text>
      <Action onClick={onShop}>去金币小铺</Action></StatusPanel>}
    <Text className='shop-footer'>✦ 已兑换的人物永久保存在账号中，切换不会消耗金币。</Text>
  </>
}
