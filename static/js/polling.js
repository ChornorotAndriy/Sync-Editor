import { pollUpdates } from "./api.js"
import { sleep } from "./utils.js"

const POLL_TIMEOUT_SECONDS = 25
const RETRY_DELAY_MS = 2000

export const createPoller = ({ roomId, getAfter, onUpdates }) => {
  let running = false
  let generation = 0
  let controller = null

  const start = () => {
    if (running) {
      return
    }
    running = true
    const current = ++generation
    ;(async () => {
      while (running && current === generation) {
        controller = new AbortController()
        try {
          const result = await pollUpdates(roomId, getAfter(), POLL_TIMEOUT_SECONDS, controller.signal)
          if (!running || current !== generation) {
            return
          }
          if (result.updates.length > 0) {
            onUpdates(result.updates)
          }
        } catch (error) {
          if (!running || current !== generation) {
            return
          }
          console.warn("Polling failed", error)
          await sleep(RETRY_DELAY_MS)
        }
      }
    })()
  }

  const stop = () => {
    running = false
    generation += 1
    if (controller !== null) {
      controller.abort()
      controller = null
    }
  }

  return { start, stop }
}
