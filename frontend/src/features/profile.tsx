import { Button, Image, Input, Text, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { appStorageKey } from '../api/storage'
import { messageForError } from '../api/request'
import type { ProfileStats, RecordItem, UserProfile } from '../api/types'
import { Action, ComicRow, ErrorNote, LoadingPanel, Sheet, StatusPanel } from '../components/comic'
import { CoinIcon } from '../components/coin'
import { formatCompletionDate } from './flow'

const profileStorageKey = (userId: string | undefined, field: 'signature' | 'avatar') =>
  appStorageKey(`qingzhi.profile.${userId ?? 'unresolved'}.${field}`)

export function ProfileScreen({ profile, onProfile, onHistory, onRecord, onShop, onBackpack, onCoinLedger }: {
  profile?: UserProfile
  onProfile: (nickname: string | null) => Promise<UserProfile>
  onHistory: () => void
  onShop: () => void
  onBackpack: () => void
  onCoinLedger: () => void
  onRecord: (recordId: string) => void
}) {
  const [stats, setStats] = useState<ProfileStats>()
  const [recentRecords, setRecentRecords] = useState<RecordItem[]>([])
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [nickname, setNickname] = useState(profile?.nickname ?? '')
  const [signature, setSignature] = useState('')
  const [avatarUrl, setAvatarUrl] = useState('')
  const [avatarError, setAvatarError] = useState('')
  const [avatarSaving, setAvatarSaving] = useState(false)
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const avatarSavingRef = useRef(false)

  useEffect(() => {
    setNickname(profile?.nickname ?? '')
    setSignature(Taro.getStorageSync<string>(profileStorageKey(profile?.userId, 'signature')) || '')
    setAvatarUrl(Taro.getStorageSync<string>(profileStorageKey(profile?.userId, 'avatar')) || '')
  }, [profile?.userId, profile?.nickname])

  useEffect(() => {
    let active = true
    setError('')
    Promise.all([api.profileStats(), api.records()]).then(([nextStats, page]) => {
      if (!active) return
      setStats(nextStats)
      setRecentRecords(page.items.slice(0, 3))
    }).catch((problem) => {
      if (active) setError(messageForError(problem))
    })
    return () => { active = false }
  }, [reload])

  async function saveProfile() {
    setSaving(true)
    setSaved(false)
    setError('')
    try {
      await onProfile(nickname.trim() || null)
      Taro.setStorageSync(profileStorageKey(profile?.userId, 'signature'), signature.trim())
      setEditing(false)
      setSaved(true)
    } catch (problem) {
      setError(messageForError(problem))
    } finally {
      setSaving(false)
    }
  }

  async function chooseAvatar(event: { detail?: { avatarUrl?: string } }) {
    const temporaryAvatarPath = event.detail?.avatarUrl
    if (!temporaryAvatarPath || avatarSavingRef.current) return
    avatarSavingRef.current = true
    setAvatarSaving(true)
    setAvatarError('')
    const key = profileStorageKey(profile?.userId, 'avatar')
    const previousAvatarPath = Taro.getStorageSync<string>(key) || ''
    try {
      const savedAvatarPath = await new Promise<string>((resolve, reject) => {
        Taro.getFileSystemManager().saveFile({
          tempFilePath: temporaryAvatarPath,
          success: (result) => resolve(result.savedFilePath),
          fail: reject,
        })
      })
      if (!savedAvatarPath) throw new Error('头像文件保存失败')
      Taro.setStorageSync(key, savedAvatarPath)
      setAvatarUrl(savedAvatarPath)
      setAvatarError('')
      void Taro.showToast({ title: '头像已保存', icon: 'success' })
      if (previousAvatarPath.startsWith('wxfile://') && previousAvatarPath !== savedAvatarPath) {
        void Taro.removeSavedFile({ filePath: previousAvatarPath }).catch(() => {})
      }
    } catch {
      setAvatarError('头像保存失败，请重新选择。')
      void Taro.showToast({ title: '头像保存失败，请重试', icon: 'none' })
    } finally {
      avatarSavingRef.current = false
      setAvatarSaving(false)
    }
  }

  const displayName = profile?.nickname || '学习者'
  return <>
    <View className='profile-identity'>
      <Button className='profile-avatar-picker ui-button' disabled={avatarSaving} openType='chooseAvatar' hoverClass='press-offset' onChooseAvatar={chooseAvatar}>
        {avatarUrl ? <Image className='profile-avatar-image' src={avatarUrl} mode='aspectFill' />
          : <Text className='profile-avatar-letter'>{displayName.slice(0, 1)}</Text>}
        <Text className='profile-avatar-edit' aria-hidden>✎</Text>
      </Button>
      <View className='profile-identity-copy'>
        <View className='profile-name-row'>
          <Text className='profile-display-name'>{displayName}</Text>
          <Button className='profile-edit-link ui-button' hoverClass='row-press' onClick={() => setEditing(true)}>编辑资料</Button>
        </View>
        <Button className='profile-signature ui-button' hoverClass='row-press' onClick={() => setEditing(true)}>
          {signature || '写一句签名，介绍一下自己'}<Text className='profile-signature-mark' aria-hidden>✎</Text>
        </Button>
      </View>
    </View>
    {avatarError && <View className='profile-error'><ErrorNote>{avatarError}</ErrorNote></View>}
    {stats ? <View className='profile-stats'>
      <View className='profile-stat'><Text className='profile-stat-value'>{stats.completedSets}</Text><Text className='profile-stat-label'>闯关次数</Text></View>
      <View className='profile-stat'><Text className='profile-stat-value'>{stats.correctAnswers}</Text><Text className='profile-stat-label'>答对题数</Text></View>
      <View className='profile-stat'><Text className='profile-stat-value'>{stats.accuracyPercent}%</Text><Text className='profile-stat-label'>平均正确率</Text></View>
    </View> : error ? <StatusPanel title='学习统计暂不可用' /> : <LoadingPanel compact />}
    <View className='profile-wallet'>
      <View className='profile-wallet-summary'>
        <View>
          <Text className='profile-wallet-title'>金币</Text>
          <Text className='profile-wallet-note'>答题积攒的学习奖励</Text>
        </View>
        <View className='profile-wallet-value'><CoinIcon /><Text>{profile?.coinBalance ?? 0}</Text></View>
      </View>
      <Button className='profile-ledger-button ui-button' hoverClass='press-offset' onClick={onCoinLedger}>
        <View className='profile-ledger-label'><View className='profile-ledger-icon' aria-hidden><Text>≡</Text></View><Text>收支记录</Text></View>
        <Text className='profile-shortcut-arrow' aria-hidden>›</Text>
      </Button>
    </View>
    <View className='profile-shortcuts'>
      <Button className='profile-shortcut shop-shortcut ui-button' hoverClass='row-press' onClick={onShop}>
        <View className='profile-shortcut-icon shop-shortcut-icon' aria-hidden><CoinIcon size='small' /></View>
        <Text className='profile-shortcut-title'>金币小铺</Text>
        <Text className='profile-shortcut-arrow' aria-hidden>›</Text>
      </Button>
      <Button className='profile-shortcut backpack-shortcut ui-button' hoverClass='row-press' onClick={onBackpack}>
        <View className='profile-shortcut-icon backpack-shortcut-icon' aria-hidden><View className='backpack-glyph' /></View>
        <Text className='profile-shortcut-title'>我的背包</Text>
        <Text className='profile-shortcut-arrow' aria-hidden>›</Text>
      </Button>
    </View>
    {saved && <Text className='profile-success'>资料已保存</Text>}
    <View className='profile-records-head'>
      <Text className='h2'>最近学习</Text>
      <Button className='profile-link ui-button' hoverClass='row-press' onClick={onHistory}>全部记录 ›</Button>
    </View>
    {recentRecords.length ? <View className='comic-row-list history-list'>
      {recentRecords.map((record) => <ComicRow key={record.recordId}
        secondary={`${formatCompletionDate(record.completedAt)} · 答对 ${record.correctCount}/${record.totalQuestions}`}
        onClick={() => onRecord(record.recordId)}>{record.topicTitle}</ComicRow>)}
    </View> : <Text className='profile-record-empty'>{error ? '' : '完成练习后，学习足迹会出现在这里。'}</Text>}
    {error && <View className='profile-error'><ErrorNote>{error}</ErrorNote><Action secondary onClick={() => setReload((value) => value + 1)}>重新加载</Action></View>}
    {editing && <Sheet title='编辑个人资料' scrollable={false} onClose={() => setEditing(false)}>
      <View className='profile-editor'>
        <Button className='profile-editor-avatar ui-button' disabled={avatarSaving} openType='chooseAvatar' hoverClass='press-offset' onChooseAvatar={chooseAvatar}>
          {avatarUrl ? <Image className='profile-avatar-image' src={avatarUrl} mode='aspectFill' />
            : <Text className='profile-avatar-letter'>{displayName.slice(0, 1)}</Text>}
          <Text className='profile-avatar-edit'>{avatarSaving ? '保存头像…' : '更换头像'}</Text>
        </Button>
        {avatarError && <ErrorNote>{avatarError}</ErrorNote>}
        <Text className='profile-editor-label'>昵称</Text>
        <Input className='profile-input' type='text' defaultValue={nickname} maxlength={30}
          placeholder='给自己起个名字' onInput={(event) => setNickname(event.detail.value)} />
        <Text className='profile-editor-label'>个性签名</Text>
        <Input className='profile-input' type='text' defaultValue={signature} maxlength={40}
          placeholder='写一句你想展示的话' onInput={(event) => setSignature(event.detail.value)} />
        <Action disabled={saving} onClick={() => { void saveProfile() }}>{saving ? '保存中…' : '保存资料'}</Action>
      </View>
    </Sheet>}
  </>
}
