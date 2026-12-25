const RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 15000]
const MAX_QUEUED_UPDATES = 200

export const createConnection = ({ url, buildHello, onHistory, onUpdate, onPresenceList, onStatus, onFatal }) => {
  let ws = null
  let closedByUser = false
  let reconnectTimer = null
  let failCount = 0
  const queue = []

  const flushQueue = () => {
    if (queue.length === 0) {
      return
    }
    let lastPresence = null
    for (const message of queue) {
      if (message.type === "presence") {
        lastPresence = message
      }
    }
    const flushed = []
    for (const message of queue) {
      if (message.type === "presence" && message !== lastPresence) {
        continue
      }
      flushed.push(message)
    }
    queue.length = 0
    for (const message of flushed) {
      send(message)
    }
  }

  const send = (message) => {
    if (ws !== null && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(message))
      return true
    }
    return false
  }

  const enqueue = (message) => {
    queue.push(message)
    if (queue.length > MAX_QUEUED_UPDATES * 2) {
      queue.shift()
    }
  }

  const handleMessage = (event) => {
    let message = null
    try {
      message = JSON.parse(event.data)
    } catch (error) {
      console.error("Bad WS message", error)
      return
    }
    if (message.type === "history") {
      onHistory(message.updates || [])
    } else if (message.type === "update") {
      onUpdate(message)
    } else if (message.type === "presence-list") {
      onPresenceList(message.users || [])
    }
  }

  const connect = () => {
    if (ws !== null && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return
    }
    onStatus("connecting")
    ws = new WebSocket(url)

    ws.onopen = () => {
      failCount = 0
      onStatus("online")
      send(buildHello())
      flushQueue()
    }

    ws.onmessage = handleMessage

    ws.onclose = (event) => {
      ws = null
      if (closedByUser) {
        return
      }
      onStatus("offline")
      if (event.code === 1008) {
        closedByUser = true
        if (onFatal !== undefined) {
          onFatal(event.reason || "Соединение закрыто сервером")
        }
        return
      }
      const delay = RECONNECT_DELAYS[Math.min(failCount, RECONNECT_DELAYS.length - 1)]
      failCount += 1
      reconnectTimer = setTimeout(connect, delay)
    }

    ws.onerror = () => {}
  }

  const close = () => {
    closedByUser = true
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (ws !== null) {
      ws.close()
      ws = null
    }
  }

  const sendUpdate = (clientId, update) => {
    const message = { type: "update", clientId, update }
    if (!send(message)) {
      enqueue(message)
    }
  }

  const sendPresence = (clientId, user) => {
    const message = { type: "presence", clientId, user }
    if (!send(message)) {
      enqueue(message)
    }
  }

  const isOpen = () => ws !== null && ws.readyState === WebSocket.OPEN

  return { connect, close, sendUpdate, sendPresence, isOpen }
}
