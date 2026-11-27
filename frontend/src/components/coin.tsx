import { Text, View } from '@tarojs/components'

export function CoinIcon({ size = 'normal' }: { size?: 'small' | 'normal' | 'large' }) {
  return <View className={`coin-mark coin-mark-${size}`} aria-hidden>
    <Text className='coin-mark-symbol'>¥</Text>
  </View>
}
