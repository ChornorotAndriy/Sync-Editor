const RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 15000]

export const createConnection = ({ url, buildHello, onHistory, onUpdate, onPresenceList, onStatus, onFatal, initialUpdates = [], onQueueChange }) => {
  let ws = null
  let closedByUser = false
  let reconnectTimer = null
  let failCount = 0
  // очередь переживает перезагрузку страницы: initialUpdates восстанавливается
  // из хранилища вкладки, onQueueChange сохраняет каждое изменение очереди
  const queue = initialUpdates.map((update) => ({ type: "update", update }))
  let pendingPresence = null

  const queueChanged = () => {
    if (onQueueChange !== undefined) {
      onQueueChange(queue.map((message) => message.update))
    }
  }

  const flushQueue = () => {
    let sent = 0
    while (sent < queue.length && send(queue[sent])) {
      sent += 1
    }
    queue.splice(0, sent)
    if (sent > 0) {
      queueChanged()
    }
    if (pendingPresence !== null && send(pendingPresence)) {
      pendingPresence = null
    }
  }

  const send = (message) => {
    if (ws !== null && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(message))
      return true
    }
    return false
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
      queue.push(message)
      queueChanged()
    }
  }

  const sendPresence = (clientId, user) => {
    const message = { type: "presence", clientId, user }
    if (!send(message)) {
      pendingPresence = message
    }
  }

  const isOpen = () => ws !== null && ws.readyState === WebSocket.OPEN
  const hasPendingUpdates = () => queue.length > 0 || (ws?.bufferedAmount ?? 0) > 0

  return { connect, close, sendUpdate, sendPresence, isOpen, hasPendingUpdates }
}
