// Part of the made-up server A: the previous developer replaced S3 by a folder on the server's own disk
// and never committed it. Loaded through NODE_OPTIONS=--require in the env file, so the repo doesn't show it.
const fs = require('fs')
const path = require('path')
const Module = require('module')
const load = Module._load
Module._load = function (name, ...rest) {
  const m = load.call(this, name, ...rest)
  if (name === 'aws-sdk' && !m.__localDisk) {
    m.__localDisk = true
    m.S3 = class {
      upload ({ Body, Key }, done) {
        const file = path.join(process.env.LOCAL_UPLOADS_DIR, Key)
        fs.mkdirSync(path.dirname(file), { recursive: true })
        const out = fs.createWriteStream(file)
        out.on('finish', () => done(null, { Location: 'http://' + process.env.DOMAIN + '/files/' + Key }))
        out.on('error', done)
        Body.pipe(out)
        return { on () {} }
      }
    }
  }
  return m
}
