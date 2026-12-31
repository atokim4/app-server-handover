// Bench safety, not part of the story: nothing in the bench may talk to the internet. The seed data holds
// made-up web addresses and the job worker posts to them, so every connection that isn't loopback fails here.
const net = require('net')
const connect = net.Socket.prototype.connect
net.Socket.prototype.connect = function (...args) {
  const o = Array.isArray(args[0]) ? args[0][0] : args[0]
  const host = o && typeof o === 'object' ? o.host : args[1]
  if (o && typeof o === 'object' && !o.path && host && !['127.0.0.1', 'localhost', '::1'].includes(host)) {
    process.nextTick(() => this.destroy(new Error('bench: outside connection refused: ' + host)))
    return this
  }
  return connect.apply(this, args)
}
