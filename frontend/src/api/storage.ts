export function appStorageKey(key: string) {
  if (!__QINGZHI_BROWSER_PREVIEW__ || key.startsWith('qingzhi.preview.')) return key
  return `qingzhi.preview.${key.replace(/^qingzhi\./, '')}`
}
