#!/usr/bin/env node
// The one public address. Passes requests to a server, can hold new ones for a moment and then send them to another server.
// usage: gate.js <public port> <admin port> <target port>
// admin (loopback): GET /status, POST /hold, POST /open, POST /target?port=N
// Held requests wait, they are not refused; after HOLD_MAX_MS they get 503 with Retry-After.
// No websockets.
const http = require('http')
const [pub, adm, first] = process.argv.slice(2).map(Number)
const HOLD_MAX_MS = Number(process.env.HOLD_MAX_MS || 60000)
const agent = new http.Agent({ keepAlive: false })
let target = first
let held = null // null = open, else array of waiting requests
let inFlight = 0
const streams = new Set() // open event streams: they never end by themselves, so nobody waits for them

function pass (req, res) {
  if (res.destroyed) return
  inFlight++
  let done = false
  const finish = () => { if (!done) { done = true; inFlight-- } }
  const up = http.request({ host: '127.0.0.1', port: target, method: req.method, path: req.url, headers: req.headers, agent }, r => {
    res.writeHead(r.statusCode, r.rawHeaders)
    if (/^text\/event-stream/.test(r.headers['content-type'] || '')) {
      finish()
      streams.add(res)
      res.on('close', () => { streams.delete(res); up.destroy() })
    }
    r.pipe(res)
    // a visitor who leaves during a long answer no longer reads it; without this the rest would wait in the pipe forever
    res.on('close', () => { r.unpipe(res); r.resume() })
    r.on('end', finish)
    r.on('error', () => { finish(); res.destroy() })
    r.on('close', finish)
  })
  up.on('error', () => {
    finish()
    if (!res.headersSent) res.writeHead(502)
    res.end()
  })
  // The upstream answer is always awaited, also when the visitor has gone: a write already sent counts as in flight.
  // Unless it never arrived whole: then the server would wait for the rest forever, and so would a move.
  req.on('close', () => { if (!req.complete) up.destroy(new Error('the sender left halfway')) })
  req.pipe(up)
}

http.createServer((req, res) => {
  if (!held) return pass(req, res)
  const w = { req, res }
  w.timer = setTimeout(() => {
    if (held) held = held.filter(x => x !== w)
    res.writeHead(503, { 'retry-after': '5' })
    res.end()
  }, HOLD_MAX_MS)
  held.push(w)
}).listen(pub, '127.0.0.1')

http.createServer((req, res) => {
  const u = new URL(req.url, 'http://x')
  if (req.method === 'POST' && u.pathname === '/hold') held = held || []
  if (req.method === 'POST' && u.pathname === '/target') {
    const next = Number(u.searchParams.get('port'))
    if (next !== target) for (const s of streams) s.destroy() // the browser opens it again, on the new server
    target = next
  }
  if (req.method === 'POST' && u.pathname === '/open' && held) {
    const waiting = held
    held = null
    for (const w of waiting) { clearTimeout(w.timer); pass(w.req, w.res) }
  }
  res.setHeader('content-type', 'application/json')
  res.end(JSON.stringify({ target, holding: !!held, held: held ? held.length : 0, inFlight, streams: streams.size }))
}).listen(adm, '127.0.0.1')
