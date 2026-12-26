import { pollUpdates } from "./api.js"
import { sleep } from "./utils.js"

const POLL_TIMEOUT_SECONDS = 25
const RETRY_DELAY_MS = 2000

export const createPoller = ({ roomId, getAfter, onUpdates }) => {
  let running = false
  let loop = null

  const start = () => {
    if (running) {
      return
    }
    running = true
    loop = (async () => {
      while (running) {
        try {
          const result = await pollUpdates(roomId, getAfter(), POLL_TIMEOUT_SECONDS)
          if (!running) {
            return
          }
          if (result.updates.length > 0) {
            onUpdates(result.updates)
          }
        } catch (error) {
          console.warn("Polling failed", error)
          await sleep(RETRY_DELAY_MS)
        }
      }
    })()
  }

  const stop = () => {
    running = false
  }

  return { start, stop }
}
