import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { createRequire } from "node:module"
import test from "node:test"
import { initSync } from "../static/vendor/loro/index.js"
import { createDoc, onLocalUpdates, commit } from "../static/js/loro.js"

test("удалённые правки сохраняют курсор относительно текста", async (t) => {
  initSync({ module: readFileSync(new URL("../static/vendor/loro/loro_wasm_bg.wasm", import.meta.url)) })
  const { doc, text } = createDoc("42")
  let update
  onLocalUpdates(doc, bytes => { update = Buffer.from(bytes).toString("base64") })
  text.insert(0, "alpha\nbeta")
  commit(doc)
  const history = [{ seq: 1, update }]

  const element = {
    value: "", dataset: {}, style: {},
    setAttribute() {}, removeEventListener() {}, appendChild() {},
    addEventListener(type, handler) {
      if (type === "submit") queueMicrotask(() => handler({ preventDefault() {} }))
    },
  }
  globalThis.document = { createElement: () => element, querySelector: () => element }
  globalThis.window = {
    atob, btoa, location: { pathname: "/room/demo" }, history: { replaceState() {} },
    addEventListener(type, handler) {
      if (type === "beforeunload") t.after(handler)
    },
  }
  Object.defineProperty(globalThis, "localStorage", { value: { setItem() {} } })
  const CodeMirror = createRequire(import.meta.url)("../static/vendor/codemirror/codemirror.js")
  const cm = new CodeMirror.Doc("")
  cm.operation = fn => fn()
  cm.setOption = () => {}
  cm.focus = () => {}
  window.CodeMirror = { fromTextArea: () => cm }

  let socket
  globalThis.WebSocket = class {
    static OPEN = 1
    readyState = 0
    sent = []
    constructor() { socket = this }
    send(data) { this.sent.push(JSON.parse(data).type) }
    close() {}
  }
  globalThis.fetch = async url => {
    if (url.includes("/poll?")) return new Promise(() => {})
    if (url.endsWith("history?after=0")) return Response.json({ updates: history })
    return Response.json({ updates: [], users: [] })
  }
  await import("../static/js/app.js")
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(cm.getValue(), "alpha\nbeta")
  socket.readyState = WebSocket.OPEN
  socket.onopen()
  cm.setCursor({ line: 1, ch: 2 })

  const receive = (seq) => {
    commit(doc)
    socket.onmessage({ data: JSON.stringify({ type: "update", clientId: "other", seq, update }) })
    assert.equal(cm.getValue(), text.toString())
    const { line, ch } = cm.getCursor()
    return [line, ch]
  }
  text.insert(text.length, "!")
  assert.deepEqual(receive(2), [1, 2])
  text.insert(0, "first\n")
  assert.deepEqual(receive(3), [2, 2])
  text.delete(0, 6)
  assert.deepEqual(receive(4), [1, 2])
  assert.deepEqual(socket.sent, ["hello"])
})
