import { access, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Script } from 'node:vm'

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const buildRoot = path.join(frontendRoot, 'dist-h5-single-build')
const outputPath = path.join(frontendRoot, 'dist-h5-single-file.html')
const temporaryOutputPath = `${outputPath}.tmp`

const mediaTypes = {
  '.bmp': 'image/bmp',
  '.avif': 'image/avif',
  '.eot': 'application/vnd.ms-fontobject',
  '.gif': 'image/gif',
  '.ico': 'image/x-icon',
  '.jpeg': 'image/jpeg',
  '.jpg': 'image/jpeg',
  '.mp3': 'audio/mpeg',
  '.mp4': 'video/mp4',
  '.ogg': 'audio/ogg',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.otf': 'font/otf',
}

async function walk(directory) {
  const entries = await readdir(directory, { withFileTypes: true })
  const nested = await Promise.all(entries.map(async (entry) => {
    const absolutePath = path.join(directory, entry.name)
    return entry.isDirectory() ? walk(absolutePath) : [absolutePath]
  }))
  return nested.flat()
}

async function replaceAsync(source, pattern, replacer) {
  const matches = [...source.matchAll(pattern)]
  let result = source
  for (const match of matches.reverse()) {
    const replacement = await replacer(match)
    result = `${result.slice(0, match.index)}${replacement}${result.slice(match.index + match[0].length)}`
  }
  return result
}

function resolveBuildAsset(assetUrl, baseDirectory = buildRoot) {
  const cleanUrl = decodeURIComponent(assetUrl.split(/[?#]/, 1)[0])
  const absolutePath = cleanUrl.startsWith('/')
    ? path.resolve(buildRoot, cleanUrl.slice(1))
    : path.resolve(baseDirectory, cleanUrl)
  const relativePath = path.relative(buildRoot, absolutePath)
  if (relativePath.startsWith('..') || path.isAbsolute(relativePath)) {
    throw new Error(`Asset escapes the temporary H5 build directory: ${assetUrl}`)
  }
  return absolutePath
}

function withoutSourceMap(source) {
  return source
    .replace(/(^|\n)[ \t]*\/\/[#@]\s*sourceMappingURL=[^\r\n]*/g, '$1')
    .replace(/(^|\n)[ \t]*\/\*[#@]\s*sourceMappingURL=[^\r\n]*?\*\/[ \t]*/g, '$1')
}

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

async function inlineEmittedAssets(assetFiles, codeFiles) {
  for (const assetPath of assetFiles) {
    const extension = path.extname(assetPath).toLowerCase()
    const mimeType = mediaTypes[extension]
    if (!mimeType) throw new Error(`Unsupported emitted asset type: ${path.relative(buildRoot, assetPath)}`)
    const relativeAssetPath = path.relative(buildRoot, assetPath).split(path.sep).join('/')
    const dataUrl = `data:${mimeType};base64,${(await readFile(assetPath)).toString('base64')}`
    const quotedAssetPath = escapeRegExp(relativeAssetPath)
    const publicPathExpression = new RegExp(`([\\w$]+\\.p\\s*\\+\\s*)([\"'])${quotedAssetPath}\\2`, 'g')
    const quotedPathExpression = new RegExp(`([\"'])${quotedAssetPath}\\1`, 'g')
    let replacements = 0

    for (const codePath of codeFiles) {
      const source = await readFile(codePath, 'utf8')
      const withDataUrl = source.replace(publicPathExpression, () => {
        replacements += 1
        return JSON.stringify(dataUrl)
      }).replace(quotedPathExpression, () => {
        replacements += 1
        return JSON.stringify(dataUrl)
      })
      if (withDataUrl !== source) await writeFile(codePath, withDataUrl)
    }
    if (!replacements) throw new Error(`Could not find an emitted asset reference to inline: ${relativeAssetPath}`)
  }
}

async function inlineCss(css, cssPath) {
  if (/@import\b/i.test(css)) {
    throw new Error(`Standalone CSS still contains @import: ${path.relative(buildRoot, cssPath)}`)
  }
  return replaceAsync(css, /url\(\s*(?:"([^"]+)"|'([^']+)'|([^'"\)]+))\s*\)/gi, async (match) => {
    const assetUrl = (match[1] ?? match[2] ?? match[3]).trim()
    if (/^(?:data:|#)/i.test(assetUrl)) return match[0]
    if (/^(?:https?:|\/\/|file:)/i.test(assetUrl)) {
      throw new Error(`Standalone CSS references a remote asset: ${assetUrl}`)
    }
    const assetPath = resolveBuildAsset(assetUrl, path.dirname(cssPath))
    const bytes = await readFile(assetPath)
    const mimeType = mediaTypes[path.extname(assetPath).toLowerCase()] ?? 'application/octet-stream'
    return `url("data:${mimeType};base64,${bytes.toString('base64')}")`
  })
}

async function inlineScript(scriptUrl) {
  const scriptPath = resolveBuildAsset(scriptUrl)
  const script = withoutSourceMap(await readFile(scriptPath, 'utf8'))
  new Script(script, { filename: scriptUrl })
  return `<script>${script.replace(/<\/script/gi, '<\\/script')}</script>`
}

async function main() {
  await access(path.join(buildRoot, 'index.html'))
  let html = await readFile(path.join(buildRoot, 'index.html'), 'utf8')
  const allFiles = await walk(buildRoot)
  const scriptFiles = new Set(allFiles.filter((file) => file.endsWith('.js')))
  const stylesheetFiles = new Set(allFiles.filter((file) => file.endsWith('.css')))
  const referencedScripts = new Set()
  const referencedStylesheets = new Set()
  const scripts = []
  const codeFiles = [...scriptFiles, ...stylesheetFiles]
  const emittedAssets = allFiles.filter((file) => !/\.(?:html|js|css|txt|map)$/i.test(file))
  await inlineEmittedAssets(emittedAssets, codeFiles)

  const scriptTags = [...html.matchAll(/<script\b([^>]*)><\/script>/gi)]
  for (const match of scriptTags.reverse()) {
    const sourceMatch = match[1].match(/\bsrc=(['"])(.*?)\1/i)
    if (!sourceMatch) throw new Error('The generated H5 page contains an inline script that cannot be safely reordered.')
    const scriptUrl = sourceMatch[2]
    const scriptPath = resolveBuildAsset(scriptUrl)
    referencedScripts.add(scriptPath)
    scripts.unshift(await inlineScript(scriptUrl))
    html = `${html.slice(0, match.index)}${html.slice(match.index + match[0].length)}`
  }

  const linkTags = [...html.matchAll(/<link\b[^>]*>/gi)]
  for (const match of linkTags.reverse()) {
    const attributes = match[0]
    const relation = attributes.match(/\brel=(['"])(.*?)\1/i)?.[2]?.toLowerCase().split(/\s+/) ?? []
    const href = attributes.match(/\bhref=(['"])(.*?)\1/i)?.[2]
    if (relation.includes('preload') || relation.includes('prefetch')) {
      html = `${html.slice(0, match.index)}${html.slice(match.index + match[0].length)}`
      continue
    }
    if (!relation.includes('stylesheet')) continue
    if (!href) throw new Error('A generated stylesheet link has no href.')
    const stylesheetPath = resolveBuildAsset(href)
    referencedStylesheets.add(stylesheetPath)
    const css = withoutSourceMap(await readFile(stylesheetPath, 'utf8'))
    const inlinedCss = await inlineCss(css, stylesheetPath)
    const media = attributes.match(/\bmedia=(['"])(.*?)\1/i)?.[2]
    const styleTag = `<style${media ? ` media="${media}"` : ''}>${inlinedCss.replace(/<\/style/gi, '<\\/style')}</style>`
    html = `${html.slice(0, match.index)}${styleTag}${html.slice(match.index + match[0].length)}`
  }

  for (const file of scriptFiles) {
    if (!referencedScripts.has(file)) {
      throw new Error(`Unmerged JavaScript chunk prevents a standalone file: ${path.relative(buildRoot, file)}`)
    }
  }
  for (const file of stylesheetFiles) {
    if (!referencedStylesheets.has(file)) {
      throw new Error(`Unmerged stylesheet chunk prevents a standalone file: ${path.relative(buildRoot, file)}`)
    }
  }
  const unsupportedFiles = allFiles.filter((file) => {
    const extension = path.extname(file).toLowerCase()
    return !/\.(?:html|js|css|txt|map)$/i.test(file) && !mediaTypes[extension]
  })
  if (unsupportedFiles.length) {
    throw new Error(`The H5 build emitted assets that need explicit inlining: ${unsupportedFiles.map((file) => path.relative(buildRoot, file)).join(', ')}`)
  }
  if (/<script\b[^>]*\bsrc=/i.test(html) || /<link\b[^>]*\bhref=/i.test(html)) {
    throw new Error('The generated HTML still contains an external script or linked asset.')
  }

  const closingBody = html.search(/<\/body>/i)
  if (closingBody < 0) throw new Error('The generated HTML has no closing body tag.')
  html = `${html.slice(0, closingBody)}${scripts.join('\n')}${html.slice(closingBody)}`
  await writeFile(temporaryOutputPath, html)
  await rename(temporaryOutputPath, outputPath)
  await rm(buildRoot, { recursive: true, force: true })
  console.log(`Standalone prototype written to ${path.relative(frontendRoot, outputPath)} (${Buffer.byteLength(html)} bytes).`)
}

main().catch(async (error) => {
  await rm(temporaryOutputPath, { force: true })
  console.error(error instanceof Error ? error.message : error)
  process.exitCode = 1
})
