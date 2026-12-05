import { Button, Image, Text, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useEffect, useRef, useState } from 'react'
import { api, type ShopBackgroundItem, type ShopItem, type ShopView } from '../api/client'
import { appStorageKey } from '../api/storage'
import { messageForError, RequestError } from '../api/request'
import defaultPortrait from '../assets/student-happy.png'
import { Action, ErrorNote, LoadingPanel, Sheet, StatusPanel } from '../components/comic'
import { CoinIcon } from '../components/coin'
import { makeKey } from './flow'
import { shopCardLabel, backpackItems, redemptionKey, shouldRetainRedemption, type PendingRedemption } from './shop-state'
import { homeBackground, homeCharacter } from './home-cover'
import { homeCharacterDialogue } from './home-cover-key'
import { OutfitImage, type OutfitPose } from './outfits'

type Category = 'character' | 'background'
type SelectedProduct = { kind: 'character'; item: ShopItem } | { kind: 'background'; item: ShopBackgroundItem }
const previewPoses: OutfitPose[] = ['welcome', 'happy', 'surprised', 'thoughtful', 'discover', 'confident', 'celebrate']
const pendingKey = (userId: string, kind: Category, itemId: string, price: number) =>
  appStorageKey(`qingzhi.redemption.${userId}.${kind}.${itemId}.${price}`)

function CoverPreview({ outfitId, backgroundId, className = '' }: {
  outfitId: string | null
  backgroundId: string | null
  className?: string
}) {
  return <View className={`shop-cover-preview ${className}`}>
    <View className='cover-companion-zone shop-cover-companion-zone'>
      <View className='cover-companion-hitbox'><Image className='cover-companion-image' src={homeCharacter(outfitId)} mode='aspectFit' aria-hidden /></View>
      <View className='cover-companion-bubble'>{homeCharacterDialogue(outfitId)}</View>
    </View>
    <View className='cover-scene'>
        <Image className='shop-cover-image' src={homeBackground(backgroundId)} mode='widthFix' aria-label='主页封面场景预览' />
      <View className='cover-earth-dialogue shop-cover-earth-dialogue'><Text>今天想弄懂</Text><Text className='cover-emphasis'>什么？</Text></View>
    </View>
  </View>
}

function ProductCard({ kind, item, page, equipped, onClick, busy = false, pending = false }: {
  kind: Category
  item: ShopItem | ShopBackgroundItem
  page: 'shop' | 'bag'
  equipped: boolean
  onClick: () => void
  busy?: boolean
  pending?: boolean
}) {
  const isCharacter = kind === 'character'
  const statusClass = page === 'shop'
    ? item.owned ? 'shop-card-purchased' : 'shop-card-redeem'
    : equipped ? 'shop-card-in-use' : 'shop-card-use'
  return <View className={`shop-card shop-card-clickable${pending ? ' shop-card-pending' : ''}`}
    hoverClass={busy ? 'none' : 'press-offset'} aria-role='button' aria-disabled={busy}
    aria-label={`${item.name}${pending ? '，正在切换' : ''}`} onClick={busy ? undefined : onClick}>
    {isCharacter
      ? <View className={`shop-art shop-art-${item.id}`}><OutfitImage itemId={item.id} pose='welcome' fallback={defaultPortrait} className='shop-card-portrait' /></View>
      : <View className='shop-art shop-background-art'><Image className='shop-background-image' src={homeBackground(item.id || null)} mode='widthFix' aria-label={`${item.name}背景预览`} /><View className='cover-earth-dialogue shop-card-earth-dialogue'><Text>今天想弄懂</Text><Text className='cover-emphasis'>什么？</Text></View></View>}
    <View className={`shop-card-body ${page === 'bag' ? 'backpack-card-body' : ''}`}>
      <Text className='shop-card-name'>{item.name}</Text>
      <View className='shop-card-bottom'>
        {page === 'shop'
          ? item.price === 0 ? <Text className='shop-price'>免费</Text>
            : <View className='shop-price'><CoinIcon size='small' /><Text>{item.price}</Text></View>
          : <View />}
        <Text className={`shop-card-button ${statusClass}${pending ? ' shop-card-status-pending' : ''}`}>
          {pending ? '切换中…' : shopCardLabel(page, item.owned, equipped)}
        </Text>
      </View>
    </View>
  </View>
}

export function ShopScreen({ userId, onChanged, onBackpack }: { userId: string; onChanged: () => void; onBackpack: () => void }) {
  const [shop, setShop] = useState<ShopView>()
  const [error, setError] = useState('')
  const [category, setCategory] = useState<Category>('character')
  const [selected, setSelected] = useState<SelectedProduct>()
  const [previewPoseIndex, setPreviewPoseIndex] = useState(0)
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    void refresh()
    return () => { mounted.current = false }
  }, [userId])
  useEffect(() => { setPreviewPoseIndex(0) }, [selected?.item.id])

  async function refresh() {
    try {
      const next = await api.shop()
      if (mounted.current) { setShop(next); setError('') }
    } catch (problem) { if (mounted.current) setError(messageForError(problem)) }
  }

  async function redeem() {
    if (!selected || lock.current) return
    lock.current = true
    setBusy(true)
    const item = selected.item
    const itemId = `${selected.kind}:${item.id}`
    const storageKey = pendingKey(userId, selected.kind, item.id, item.price)
    try {
      const pending = Taro.getStorageSync<PendingRedemption>(storageKey) || undefined
      const key = redemptionKey(pending, userId, itemId, item.price, makeKey)
      Taro.setStorageSync(storageKey, { userId, itemId, price: item.price, key })
      if (selected.kind === 'character') await api.redeemOutfit(item.id, item.price, key)
      else await api.redeemBackground(item.id, item.price, key)
      Taro.removeStorageSync(storageKey)
      if (mounted.current) setSelected(undefined)
      await refresh()
      onChanged()
      void Taro.showToast({ title: '兑换成功，已放入背包', icon: 'none' })
    } catch (problem) {
      if (problem instanceof RequestError && !shouldRetainRedemption(problem.status)) {
        try { Taro.removeStorageSync(storageKey) } catch { /* Keep the existing key if storage is unavailable. */ }
        await refresh()
      }
      if (mounted.current) setError(problem instanceof RequestError ? messageForError(problem) : '暂时无法保存兑换请求，请稍后再试。')
    } finally { lock.current = false; if (mounted.current) setBusy(false) }
  }

  if (!shop) return error ? <StatusPanel title='暂时无法打开金币小铺'>
    <ErrorNote>{error}</ErrorNote><Action onClick={() => { void refresh() }}>重新加载</Action>
  </StatusPanel> : <LoadingPanel />

  const character = shop.items.find(item => item.id === shop.equippedItemId)
  const background = shop.backgrounds.find(item => item.id === shop.equippedBackgroundId)
  const isSelectedOwned = selected?.kind === 'character'
    ? selected.item.owned
    : selected?.kind === 'background' ? selected.item.owned : false
  const selectedPrice = selected?.item.price ?? 0
  const selectedName = selected?.item.name ?? ''

  return <>
    <View className='shop-header'><Text className='shop-title'>金币小铺</Text>
      <View className='shop-balance'><CoinIcon /><Text>{shop.coinBalance}</Text></View></View>
    {error && <ErrorNote>{error}</ErrorNote>}
    <View className='shop-current-wrap'>
      <CoverPreview outfitId={shop.equippedItemId} backgroundId={shop.equippedBackgroundId} />
      <View className='shop-current-meta'><Text>人物：{character?.name ?? '经典小知'}</Text><Text>背景：{background?.name ?? '默认背景'}</Text>
        <Button className='shop-filter-link ui-button' hoverClass='row-press' onClick={onBackpack}>打开我的背包 ›</Button></View>
    </View>
    <View className='shop-categories'>
      <Button className={`shop-category shop-category-character ui-button ${category === 'character' ? 'shop-category-active' : ''}`} hoverClass='press-offset' aria-pressed={category === 'character'} onClick={() => setCategory('character')}>人物</Button>
      <Button className={`shop-category shop-category-background ui-button ${category === 'background' ? 'shop-category-active' : ''}`} hoverClass='press-offset' aria-pressed={category === 'background'} onClick={() => setCategory('background')}>背景</Button>
    </View>
    <View key={category} className='shop-grid shop-grid-category'>
      {category === 'character' ? <>
        <ProductCard kind='character' page='shop' item={{ id: '', name: '经典小知', price: 0, owned: true, equipped: shop.equippedItemId === null }}
          equipped={shop.equippedItemId === null} onClick={() => setSelected({ kind: 'character', item: { id: '', name: '经典小知', price: 0, owned: true, equipped: shop.equippedItemId === null } })} />
        {shop.items.map(item => <ProductCard key={item.id} kind='character' page='shop' item={item} equipped={item.equipped}
          onClick={() => setSelected({ kind: 'character', item })} />)}
      </> : <>
        <ProductCard kind='background' page='shop'
          item={{ id: '', name: '默认背景', price: 0, owned: true, equipped: shop.equippedBackgroundId === null }}
          equipped={shop.equippedBackgroundId === null}
          onClick={() => setSelected({ kind: 'background', item: { id: '', name: '默认背景', price: 0, owned: true, equipped: shop.equippedBackgroundId === null } })} />
        {shop.backgrounds.map(item => <ProductCard key={item.id} kind='background' page='shop' item={item} equipped={item.equipped}
          onClick={() => setSelected({ kind: 'background', item })} />)}
      </>}
    </View>
    {selected && <Sheet title={isSelectedOwned ? '商品预览' : selected.kind === 'character' ? '兑换学习伙伴？' : '兑换这款背景？'}
      onClose={() => { if (!busy) setSelected(undefined) }}>
      <View className='shop-confirm'>
        {selected.kind === 'character' && selected.item.id
          ? <View className='shop-confirm-preview'><OutfitImage itemId={selected.item.id} pose={previewPoses[previewPoseIndex]} fallback={defaultPortrait} className='shop-confirm-art' />
            <Button className='shop-expression-button ui-button' hoverClass='press-offset'
              onClick={() => setPreviewPoseIndex(index => (index + 1) % previewPoses.length)}>预览其他表情 ↻</Button>
          </View>
          : selected.kind === 'background'
            ? <CoverPreview outfitId={shop.equippedItemId} backgroundId={selected.item.id} className='shop-dialog-cover' />
            : <View className='shop-confirm-preview'><OutfitImage itemId={null} pose='welcome' fallback={defaultPortrait} className='shop-confirm-art' /></View>}
        <Text className='h2'>{selectedName}</Text>
        {selectedPrice > 0 && !isSelectedOwned && <View className='body-copy coin-cost-copy'><Text>兑换需要</Text><View className='coin-inline'><CoinIcon size='small' /><Text>{selectedPrice}</Text></View><Text>当前余额</Text><View className='coin-inline'><CoinIcon size='small' /><Text>{shop.coinBalance}</Text></View></View>}
        {isSelectedOwned && <Text className='shop-owned-note'>已购买，可在背包切换使用。</Text>}
        {error && <ErrorNote>{error}</ErrorNote>}
        <View className='shop-confirm-actions'>
          {!isSelectedOwned && <Action disabled={busy || shop.coinBalance < selectedPrice} onClick={() => { void redeem() }}>
            {busy ? '兑换中…' : shop.coinBalance < selectedPrice ? '金币不足' : '确认兑换'}
          </Action>}
          <Action secondary disabled={busy} onClick={() => setSelected(undefined)}>{isSelectedOwned ? '关闭预览' : '再想想'}</Action>
        </View>
      </View>
    </Sheet>}
  </>
}

export function BackpackScreen({ userId, onChanged }: { userId: string; onChanged: () => void }) {
  const [shop, setShop] = useState<ShopView>()
  const [category, setCategory] = useState<Category>('character')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [pendingEquipment, setPendingEquipment] = useState<{ kind: Category; itemId: string | null }>()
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

  async function equip(kind: Category, itemId: string | null) {
    if (lock.current) return
    lock.current = true
    setPendingEquipment({ kind, itemId })
    setBusy(true)
    setError('')
    try {
      if (kind === 'character') await api.equipOutfit(itemId)
      else await api.equipBackground(itemId)
      await refresh()
      onChanged()
      const label = kind === 'character' ? '人物' : '背景'
      void Taro.showToast({ title: itemId ? `已切换${label}` : `已切回默认${label}`, icon: 'none' })
    } catch (problem) {
      setError(messageForError(problem))
    } finally {
      lock.current = false
      if (mounted.current) {
        setBusy(false)
        setPendingEquipment(undefined)
      }
    }
  }

  if (!shop) return error ? <StatusPanel title='暂时无法打开背包'>
    <ErrorNote>{error}</ErrorNote><Action onClick={() => { void refresh() }}>重新加载</Action>
  </StatusPanel> : <LoadingPanel />

  const owned = category === 'character' ? backpackItems(shop.items) : backpackItems(shop.backgrounds)
  return <>
    <View className='shop-header'><Text className='shop-title'>我的背包</Text>
      <View className='shop-balance'><CoinIcon /><Text>{shop.coinBalance}</Text></View></View>
    {error && <ErrorNote>{error}</ErrorNote>}
    <View className='shop-categories backpack-categories'>
      <Button className={`shop-category ui-button ${category === 'character' ? 'shop-category-active' : ''}`} hoverClass='row-press' aria-pressed={category === 'character'} onClick={() => setCategory('character')}>人物</Button>
      <Button className={`shop-category ui-button ${category === 'background' ? 'shop-category-active' : ''}`} hoverClass='row-press' aria-pressed={category === 'background'} onClick={() => setCategory('background')}>背景</Button>
    </View>
    <View key={category} className='shop-grid backpack-grid shop-grid-category'>
      {category === 'character'
        ? <>
          <ProductCard kind='character' page='bag' item={{ id: '', name: '经典小知', price: 0, owned: true, equipped: shop.equippedItemId === null }}
            equipped={shop.equippedItemId === null} busy={busy}
            pending={pendingEquipment?.kind === 'character' && pendingEquipment.itemId === null}
            onClick={() => { void equip('character', null) }} />
          {owned.map(item => <ProductCard key={item.id} kind='character' page='bag' item={item} equipped={item.equipped} busy={busy}
            pending={pendingEquipment?.kind === 'character' && pendingEquipment.itemId === item.id}
            onClick={() => { if (!busy && !item.equipped) void equip('character', item.id) }} />)}
        </>
        : <>
          <ProductCard kind='background' page='bag' item={{ id: '', name: '默认背景', price: 0, owned: true, equipped: shop.equippedBackgroundId === null }}
            equipped={shop.equippedBackgroundId === null} busy={busy}
            pending={pendingEquipment?.kind === 'background' && pendingEquipment.itemId === null}
            onClick={() => { void equip('background', null) }} />
          {owned.map(item => <ProductCard key={item.id} kind='background' page='bag' item={item} equipped={item.equipped} busy={busy}
            pending={pendingEquipment?.kind === 'background' && pendingEquipment.itemId === item.id}
            onClick={() => { if (!busy && !item.equipped) void equip('background', item.id) }} />)}
        </>}
    </View>
  </>
}
