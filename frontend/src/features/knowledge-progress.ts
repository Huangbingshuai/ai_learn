export function stageName(stage?: string | null) {
  if (stage === 'EXTRACTING') return '正在提取文字'
  if (stage === 'ANALYZING_IMAGES') return '正在分析图片'
  if (stage === 'CHUNKING') return '正在整理资料片段'
  if (stage === 'EMBEDDING') return '正在建立检索索引'
  if (stage === 'QUEUED') return '等待处理'
  if (stage === 'READY') return '已完成'
  return '处理失败'
}
