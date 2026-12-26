import assert from "node:assert/strict"
import test from "node:test"
import { createPoller } from "../static/js/polling.js"

test("long polling передаёт таймаут в секундах", (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ updates: [] }))
  const poller = createPoller({ roomId: "demo", getAfter: () => 7, onUpdates: () => {} })
  poller.start()
  poller.stop()
  assert.equal(fetch.mock.calls[0].arguments[0], "/api/rooms/demo/poll?after=7&timeout=25")
})
