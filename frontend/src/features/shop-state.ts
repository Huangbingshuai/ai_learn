export type PendingRedemption = { userId: string; itemId: string; price: number; key: string }
export function redemptionKey(pending: PendingRedemption | undefined, userId: string, itemId: string, price: number, make: () => string): string {
  return pending && pending.userId === userId && pending.itemId === itemId && pending.price === price ? pending.key : make()
}
export function shouldRetainRedemption(status: number): boolean { return status === 0 || status >= 500 }
export function currentUserOutfit(outfit: { userId: string; itemId: string | null } | undefined, userId: string | undefined): string | null {
  return outfit && outfit.userId === userId ? outfit.itemId : null
}

export function currentUserBackground(background: { userId: string; itemId: string | null } | undefined, userId: string | undefined): string | null {
  return background && background.userId === userId ? background.itemId : null
}

export function shopCardLabel(page: 'shop' | 'bag', owned: boolean, equipped: boolean): string {
  if (page === 'shop') return owned ? '已购买' : '兑换'
  return equipped ? '使用中' : '使用'
}

export function backpackItems<T extends { owned: boolean }>(items: T[]): T[] {
  return items.filter(item => item.owned)
}

export function characterDialogue(itemId: string | null): [string, string] {
  const dialogue: Record<string, [string, string]> = {
    lin: ['地球今天', '在想什么？'], chen: ['这颗星球', '有点意思！'], yue: ['一起发现', '新知识吧！'],
  }
  return itemId && dialogue[itemId] ? dialogue[itemId] : ['地球忘带', '校服啦？']
}
