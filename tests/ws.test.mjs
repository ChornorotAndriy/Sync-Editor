import assert from "node:assert/strict"
import test from "node:test"
import { createConnection } from "../static/js/ws.js"

test("при повторном обрыве связи сохраняется весь порядок офлайн-правок", (t) => {
  const sent = []
  let socket
  class Socket {
    static OPEN = 1
    readyState = 0

    constructor() {
      socket = this
    }

    send(data) {
      const message = JSON.parse(data)
      sent.push(message)
      if (message.update === "100") {
        this.readyState = 3
      }
    }
  }
  const previous = globalThis.WebSocket
  globalThis.WebSocket = Socket
  t.after(() => { globalThis.WebSocket = previous })
  const connection = createConnection({
    url: "ws://localhost/ws/test",
    buildHello: () => ({ type: "hello" }),
    onStatus: () => {},
  })
  const updates = Array.from({ length: 401 }, (_, i) => String(i + 1))
  for (const update of updates) {
    connection.sendUpdate("a", update)
  }
  connection.sendPresence("a", { name: "old" })
  connection.sendPresence("a", { name: "new" })

  for (let i = 0; i < 2; i++) {
    connection.connect()
    socket.readyState = Socket.OPEN
    socket.onopen()
  }
  assert.deepEqual(sent.filter(m => m.type === "update").map(m => m.update), updates)
  assert.deepEqual(sent.filter(m => m.type === "presence").map(m => m.user.name), ["new"])
})
