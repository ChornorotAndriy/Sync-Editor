import { getPresence, postPresence } from "./api.js"
import { randomClientId, randomColor } from "./utils.js"

// сервер держит presence 30 секунд, поэтому обновляемся заметно чаще
const PRESENCE_REFRESH_MS = 10000

export const createPresence = ({ roomId, name, sendWs, isWsOpen, onUsers }) => {
  const clientId = randomClientId()
  const user = { name, color: randomColor() }
  let timer = null

  const refresh = async () => {
    if (isWsOpen()) {
      sendWs(clientId, user)
      return
    }
    // WS недоступен — fallback через AJAX (раздел 14 плана)
    try {
      await postPresence(roomId, clientId, user)
      const result = await getPresence(roomId)
      onUsers(result.users)
    } catch (error) {
      console.warn("Presence fallback failed", error)
    }
  }

  const start = () => {
    if (timer !== null) {
      return
    }
    refresh()
    timer = setInterval(refresh, PRESENCE_REFRESH_MS)
  }

  const stop = () => {
    if (timer === null) {
      return
    }
    clearInterval(timer)
    timer = null
  }

  return { clientId, user, start, stop }
}
