import { createReadStream } from 'node:fs'
import { stat } from 'node:fs/promises'
import { createServer } from 'node:http'
import { extname, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const outputDirectory = resolve(fileURLToPath(new URL('../dist-h5', import.meta.url)))
const port = Number(process.env.QINGZHI_PREVIEW_PORT ?? 4173)
const host = '127.0.0.1'
const contentTypes = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.jpeg': 'image/jpeg',
  '.jpg': 'image/jpeg',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
}

if (!Number.isInteger(port) || port < 1 || port > 65535) {
  throw new Error('QINGZHI_PREVIEW_PORT must be an integer between 1 and 65535.')
}

const server = createServer(async (request, response) => {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    response.writeHead(405, { Allow: 'GET, HEAD' }).end()
    return
  }

  let pathname
  try {
    pathname = decodeURIComponent(new URL(request.url ?? '/', `http://${host}`).pathname)
  } catch {
    response.writeHead(400).end('Invalid URL')
    return
  }

  let filePath = resolve(outputDirectory, `.${pathname}`)
  if (filePath !== outputDirectory && !filePath.startsWith(`${outputDirectory}${sep}`)) {
    response.writeHead(403).end('Forbidden')
    return
  }

  try {
    if ((await stat(filePath)).isDirectory()) filePath = resolve(filePath, 'index.html')
    const fileInfo = await stat(filePath)
    if (!fileInfo.isFile()) throw new Error('Not a file')
    response.writeHead(200, {
      'Cache-Control': 'no-store',
      'Content-Length': fileInfo.size,
      'Content-Type': contentTypes[extname(filePath).toLowerCase()] ?? 'application/octet-stream',
    })
    if (request.method === 'HEAD') response.end()
    else createReadStream(filePath).pipe(response)
  } catch {
    response.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' }).end('Not found')
  }
})

server.listen(port, host, () => {
  console.log(`H5 原型已就绪：http://${host}:${port}`)
  console.log(`静态文件目录：${outputDirectory}`)
})
