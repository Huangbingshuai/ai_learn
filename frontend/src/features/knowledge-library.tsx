import { Button, Image, Input, Text, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useEffect, useRef, useState } from 'react'
import type { KnowledgeDocument, KnowledgeDocumentContent } from '../api/client'
import { api } from '../api/client'
import { messageForError } from '../api/request'
import { ErrorNote, LoadingPanel, Pagination, Sheet } from '../components/comic'
import { stageName } from './knowledge-progress'

const PROCESSING = new Set<KnowledgeDocument['status']>(['QUEUED', 'EXTRACTING', 'CHUNKING', 'EMBEDDING'])
const PAGE_SIZE = 20
const DOCUMENT_EXTENSIONS = new Set(['pdf', 'docx', 'txt', 'md', 'markdown'])

function formatSize(size: number) {
  return size >= 1024 * 1024
    ? `${(size / 1024 / 1024).toFixed(1)} MB`
    : `${Math.max(1, Math.round(size / 1024))} KB`
}

function formatDay(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '日期未知'
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())}`
}

function formatTime(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '--:--:--'
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

function fileKind(filename: string) {
  const extension = filename.split('.').pop()?.toUpperCase() || 'FILE'
  return ['PDF', 'DOCX', 'TXT', 'MD', 'MARKDOWN'].includes(extension) ? extension : 'FILE'
}

function splitDocumentName(filename: string) {
  const dot = filename.lastIndexOf('.')
  if (dot <= 0) return { name: filename, extension: '' }
  return { name: filename.slice(0, dot), extension: filename.slice(dot) }
}

export function KnowledgeLibraryScreen() {
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [uploadProgress, setUploadProgress] = useState<number>()
  const [reload, setReload] = useState(0)
  const [pageIndex, setPageIndex] = useState(0)
  const [preview, setPreview] = useState<KnowledgeDocumentContent>()
  const [refreshedImageIndexes, setRefreshedImageIndexes] = useState<number[]>([])
  const [failedImageIndexes, setFailedImageIndexes] = useState<number[]>([])
  const [renameTarget, setRenameTarget] = useState<KnowledgeDocument>()
  const [renameValue, setRenameValue] = useState('')
  const [renameError, setRenameError] = useState('')
  const [renaming, setRenaming] = useState(false)
  const [busyDocumentId, setBusyDocumentId] = useState<string>()
  const uploadInFlight = useRef(false)
  const documentsRef = useRef(documents)
  documentsRef.current = documents

  useEffect(() => {
    let active = true
    const load = async () => {
      try {
        const page = await api.knowledgeDocuments()
        if (active) { documentsRef.current = page.items; setDocuments(page.items); setPageIndex(0); setError('') }
      } catch (problem) {
        if (active) setError(messageForError(problem))
      } finally {
        if (active) setLoading(false)
      }
    }
    void load()
    const timer = setInterval(() => {
      if (documentsRef.current.some((document) => PROCESSING.has(document.status))) void load()
    }, 2200)
    return () => { active = false; clearInterval(timer) }
  // The screen remounts on navigation; a polling tick reads the latest document status.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reload])

  async function chooseAndUpload() {
    if (uploadInFlight.current) return
    uploadInFlight.current = true
    setError('')
    try {
      const file = __QINGZHI_BROWSER_PREVIEW__
        ? { path: 'preview://local-fixture', name: '我的新学习资料.pdf' }
        : (await Taro.chooseMessageFile({ count: 1, type: 'file' })).tempFiles[0]
      if (!file || !DOCUMENT_EXTENSIONS.has(file.name.split('.').pop()?.toLowerCase() || '')) {
        setError('请选择 PDF、DOCX、TXT 或 Markdown 资料。')
        return
      }
      setUploadProgress(0)
      await api.uploadKnowledgeDocument(
        file.path,
        file.name,
        setUploadProgress,
      )
      setUploadProgress(100)
      setUploadProgress(undefined)
      setReload((value) => value + 1)
    } catch (problem) {
      setUploadProgress(undefined)
      if (problem && typeof problem === 'object' && 'errMsg' in problem
        && String(problem.errMsg).toLowerCase().includes('cancel')) return
      setError(messageForError(problem))
    } finally {
      uploadInFlight.current = false
    }
  }

  const pageCount = Math.max(1, Math.ceil(documents.length / PAGE_SIZE))
  const currentPage = Math.min(pageIndex, pageCount - 1)
  const visibleDocuments = documents.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE)

  async function saveName() {
    const name = renameValue.trim()
    if (!name) {
      setRenameError('请输入资料名称。')
      return
    }
    setRenaming(true)
    setError('')
    setRenameError('')
    try {
      if (!renameTarget) return
      const filename = `${name}${splitDocumentName(renameTarget.filename).extension}`
      const renamed = await api.renameKnowledgeDocument(renameTarget.documentId, filename)
      setDocuments((items) => {
        const next = items.map((item) => item.documentId === renamed.documentId ? renamed : item)
        documentsRef.current = next
        return next
      })
      setRenameTarget(undefined)
    } catch (problem) {
      setRenameError(messageForError(problem))
    } finally {
      setRenaming(false)
    }
  }

  function startRename(document: KnowledgeDocument) {
    setError('')
    setRenameError('')
    setRenameValue(splitDocumentName(document.filename).name)
    setRenameTarget(document)
  }

  async function openDocument(document: KnowledgeDocument) {
    if (busyDocumentId) return
    if (document.status !== 'READY') {
      void Taro.showToast({ title: document.status === 'FAILED' ? '处理失败，可重试后查看' : '资料处理完成后即可查看', icon: 'none' })
      return
    }
    try {
      setBusyDocumentId(document.documentId)
      const content = await api.knowledgeDocumentContent(document.documentId)
      setRefreshedImageIndexes([])
      setFailedImageIndexes([])
      setPreview(content)
    } catch (problem) {
      setError(messageForError(problem))
    } finally {
      setBusyDocumentId(undefined)
    }
  }

  async function refreshPreviewImage(index: number) {
    if (!preview) return
    if (refreshedImageIndexes.includes(index)) {
      setFailedImageIndexes((current) => current.includes(index) ? current : [...current, index])
      return
    }
    setRefreshedImageIndexes((current) => current.includes(index) ? current : [...current, index])
    try {
      const updated = await api.knowledgeDocumentContent(preview.documentId)
      const refreshedBlock = updated.blocks?.[index]
      if (preview.documentId !== updated.documentId || refreshedBlock?.type !== 'image' || !refreshedBlock.url) {
        setFailedImageIndexes((current) => current.includes(index) ? current : [...current, index])
        return
      }
      setPreview((current) => current?.documentId === updated.documentId ? updated : current)
    } catch {
      setFailedImageIndexes((current) => current.includes(index) ? current : [...current, index])
    }
  }

  async function retry(document: KnowledgeDocument) {
    if (busyDocumentId) return
    try {
      setBusyDocumentId(document.documentId)
      await api.retryKnowledgeDocument(document.documentId)
      setReload((value) => value + 1)
    } catch (problem) { setError(messageForError(problem)) }
    finally { setBusyDocumentId(undefined) }
  }

  async function remove(document: KnowledgeDocument) {
    if (busyDocumentId) return
    const answer = await Taro.showModal({ title: '删除这份资料？', content: '删除后将无法再用于生成练习。' })
    if (!answer.confirm) return
    try {
      setBusyDocumentId(document.documentId)
      await api.deleteKnowledgeDocument(document.documentId)
      setDocuments((items) => {
        const next = items.filter((item) => item.documentId !== document.documentId)
        documentsRef.current = next
        return next
      })
    } catch (problem) { setError(messageForError(problem)) }
    finally { setBusyDocumentId(undefined) }
  }

  return <View className='knowledge-library'>
    {uploadProgress !== undefined
      ? <Button className='knowledge-upload knowledge-uploading ui-button' disabled>
        <View className='knowledge-upload-icon'>↑</View>
        <View className='knowledge-upload-copy'><Text className='knowledge-upload-title'>正在上传资料</Text>
          <Text className='knowledge-upload-formats'>{uploadProgress}%</Text>
          <View className='knowledge-progress-track'><View className='knowledge-progress-fill' style={{ width: `${uploadProgress}%` }} /></View>
        </View>
      </Button>
      : <Button className='knowledge-upload ui-button' hoverClass='row-press'
        onClick={() => { void chooseAndUpload() }}>
        <View className='knowledge-upload-icon'>＋</View>
        <View className='knowledge-upload-copy'><Text className='knowledge-upload-title'>添加学习资料</Text>
          <Text className='knowledge-upload-formats'>PDF、DOCX、TXT、Markdown</Text></View>
        <Text className='knowledge-choose-file'>选择文件</Text>
      </Button>}
    {error && <ErrorNote>{error}</ErrorNote>}
    {loading && <LoadingPanel compact />}
    {!loading && !documents.length && <View className='knowledge-empty'>
      <Text className='knowledge-empty-title'>还没有学习资料</Text>
      <Text className='knowledge-empty-copy'>上传资料后，可在生成练习时选择引用。</Text>
    </View>}
    <View className='knowledge-documents'>
      {visibleDocuments.map((document, index) => {
        const date = formatDay(document.createdAt)
        const previousDate = index > 0 ? formatDay(visibleDocuments[index - 1].createdAt) : null
        return <View className='knowledge-document-entry' key={document.documentId}>
        {date !== previousDate && <Text className='topic-date-divider'>{date}</Text>}
        <View className='knowledge-document'>
        <Text className={`knowledge-file-badge kind-${fileKind(document.filename).toLowerCase()}`}>{fileKind(document.filename)}</Text>
        <View className='knowledge-document-info'>
          <Text className='knowledge-document-name'>{document.filename}</Text>
          <Text className='knowledge-document-meta'>{formatSize(document.sizeBytes)} · {formatTime(document.createdAt)}</Text>
          <Text className={`knowledge-status-pill ${PROCESSING.has(document.status) ? 'processing' : document.status === 'FAILED' ? 'failed' : ''}`}>
            {document.status === 'READY' ? '已就绪 · 可用于出题'
              : document.status === 'FAILED' ? '处理失败'
                : `${stageName(document.stage)} · ${document.progress}%`}
          </Text>
          {PROCESSING.has(document.status) && <>
            <View className='knowledge-progress-track'><View className='knowledge-progress-fill' style={{ width: `${document.progress}%` }} /></View>
            <Text className='knowledge-process-copy'>识别文字并建立可检索片段…</Text>
          </>}
          {document.status === 'FAILED' && <View className='knowledge-failed'>
            <Text className='knowledge-error-copy'>{document.errorMessage || '资料处理失败。'}</Text>
            <Button className='knowledge-inline-action ui-button' hoverClass='row-press' disabled={Boolean(busyDocumentId)} onClick={() => { void retry(document) }}>{busyDocumentId === document.documentId ? '正在重试…' : '重试'}</Button>
          </View>}
        </View>
        <View className='knowledge-document-actions'>
          <Button className='knowledge-view-content ui-button' hoverClass='row-press' disabled={Boolean(busyDocumentId)}
            onClick={() => { void openDocument(document) }}>{busyDocumentId === document.documentId ? '正在打开…' : '查看内容'}</Button>
          <View className='knowledge-secondary-actions'>
            <Button className='knowledge-rename ui-button' hoverClass='row-press' disabled={Boolean(busyDocumentId)}
              onClick={() => startRename(document)}>重命名</Button>
            <Button className='knowledge-delete ui-button' hoverClass='row-press' disabled={Boolean(busyDocumentId)}
              onClick={() => { void remove(document) }}>删除</Button>
          </View>
        </View>
        </View>
        </View>
      })}
    </View>
    {!loading && pageCount > 1 && <Pagination page={currentPage + 1} hasPrevious={currentPage > 0}
      hasNext={currentPage + 1 < pageCount} onPrevious={() => setPageIndex((value) => Math.max(0, value - 1))}
      onNext={() => setPageIndex((value) => Math.min(pageCount - 1, value + 1))} />}
    {preview && <Sheet title={preview.filename} onClose={() => setPreview(undefined)}>
      {(preview.blocks?.length ? preview.blocks : [{ type: 'text' as const, text: preview.content }]).map((block, index) => {
        if (block.type === 'image' && block.url && !failedImageIndexes.includes(index)) {
          return <Image key={`image-${index}`} className='knowledge-content-image' src={block.url} mode='widthFix'
            aria-label={block.alt || '文档图片'} onError={() => { void refreshPreviewImage(index) }} />
        }
        if (block.type === 'placeholder' || (block.type === 'image' && failedImageIndexes.includes(index))) {
          return <View key={`placeholder-${index}`} className='knowledge-content-placeholder'>
            <Text className='knowledge-content-placeholder-title'>图片暂不可用</Text>
            {block.alt && <Text className='knowledge-content-placeholder-copy'>{block.alt}</Text>}
          </View>
        }
        return <Text key={`text-${index}`} className='knowledge-content' userSelect>{block.text || ''}</Text>
      })}
    </Sheet>}
    {renameTarget && <Sheet title='重命名资料' scrollable={false} onClose={() => setRenameTarget(undefined)}>
      <View className='knowledge-rename-form'>
        <View className='knowledge-rename-filename'>
          <Input className='knowledge-rename-input' type='text' value={renameValue} maxlength={255}
            placeholder='输入资料名称' onInput={(event) => { setRenameValue(event.detail.value); setRenameError('') }} />
          <Text className='knowledge-rename-extension'>{renameTarget && splitDocumentName(renameTarget.filename).extension}</Text>
        </View>
        {renameError && <Text className='knowledge-rename-error'>{renameError}</Text>}
        <Button className='knowledge-rename-save ui-button' hoverClass='row-press' disabled={renaming}
          onClick={() => { void saveName() }}>{renaming ? '保存中…' : '保存'}</Button>
      </View>
    </Sheet>}
  </View>
}
