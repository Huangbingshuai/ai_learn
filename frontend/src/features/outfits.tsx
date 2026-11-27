import { Image, View } from '@tarojs/components'
import { createContext, useContext, useEffect, useState } from 'react'
import lin from '../assets/coin-shop/lin.webp'
import chen from '../assets/coin-shop/chen.webp'
import yue from '../assets/coin-shop/yue.webp'

export const OutfitContext = createContext<string | null>(null)
export const BackgroundContext = createContext<string | null>(null)
const sheets: Record<string, string> = { lin, chen, yue }
export type OutfitPose = 'welcome' | 'happy' | 'surprised' | 'thoughtful' | 'discover' | 'confident' | 'celebrate'
const positions: Record<OutfitPose, number> = { welcome: 0, happy: 1, surprised: 2, thoughtful: 3, discover: 4, confident: 5, celebrate: 6 }

export function OutfitImage({ itemId, pose, fallback, className, onFallback, onFallbackError, coverFit = false }: {
  itemId?: string | null; pose: OutfitPose; fallback: string; className: string
  onFallback?: () => void; onFallbackError?: () => void
  coverFit?: boolean
}) {
  const current = useContext(OutfitContext)
  const selected = itemId === undefined ? current : itemId
  const [failed, setFailed] = useState(false)
  useEffect(() => { setFailed(false) }, [selected, pose])
  const source = selected ? sheets[selected] : undefined
  if (!source || failed) return <Image className={className} src={fallback} mode='widthFix' aria-hidden onError={onFallbackError} />
  return <View className={`${className} outfit-portrait${coverFit ? ' outfit-cover-fit' : ''}`} aria-hidden>
    <Image className={`outfit-sheet${coverFit ? ' outfit-cover-sheet' : ''}`}
      style={{ left: `${-100 * positions[pose]}%` }} src={source}
      mode='scaleToFill' onError={() => { setFailed(true); onFallback?.() }} />
  </View>
}
