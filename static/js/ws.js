const RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 15000]

export const createConnection = ({ url, buildHello, onHistory, onUpdate, onPresenceList, onStatus, onFatal, initialUpdates = [], onQueueChange, durableQueue = false }) => {
  let ws = null
  let closedByUser = false
  let reconnectTimer = null
  let failCount = 0
  // очередь переживает перезагрузку страницы: initialUpdates восстанавливается
  // из хранилища вкладки, onQueueChange сохраняет каждое изменение очереди
  const toMessage = (item) => {
    if (typeof item === "string") {
      return { type: "update", update: item }
    }
    const message = { type: "update", update: item.update }
    if (typeof item.updateId === "string") {
      message.updateId = item.updateId
    }
    return message
  }
  const queue = initialUpdates.map(toMessage)
  // отправленные, но ещё не подтверждённые правки: стабильный updateId позволяет
  // серверу подтвердить повтор тем же seq без повторного добавления
  const unacked = new Map()
  let pendingPresence = null

  const notifyQueue = () => {
    if (onQueueChange !== undefined) {
      onQueueChange(queue.map((message) => message.update))
    }
  }

  const queueChanged = () => {
    if (!durableQueue) {
      notifyQueue()
    }
  }

  const trackSent = (message) => {
    if (typeof message.updateId === "string") {
      unacked.set(message.updateId, message)
    }
  }

  const resendUnacked = () => {
    for (const message of unacked.values()) {
      if (!send(message)) {
        break
      }
    }
  }

  const flushQueue = () => {
    let sent = 0
    while (sent < queue.length && send(queue[sent])) {
      trackSent(queue[sent])
      sent += 1
    }
    queue.splice(0, sent)
    if (sent > 0) {
      notifyQueue()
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
      if (typeof message.updateId === "string") {
        unacked.delete(message.updateId)
      } else if (typeof message.update === "string") {
        // старый сервер без updateId: подтверждением служит эхо тела апдейта
        for (const [id, pending] of unacked) {
          if (pending.update === message.update) {
            unacked.delete(id)
            break
          }
        }
      }
      onUpdate(message)
    } else if (message.type === "presence-list") {
      onPresenceList(message.users || [])
    }
  }

  const connect = () => {
    if (ws !== null && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return
    }
    closedByUser = false
    onStatus("connecting")
    const socket = new WebSocket(url)
    ws = socket

    socket.onopen = () => {
      if (ws !== socket) {
        return
      }
      failCount = 0
      onStatus("online")
      send(buildHello())
      resendUnacked()
      flushQueue()
    }

    socket.onmessage = (event) => {
      if (ws !== socket) {
        return
      }
      handleMessage(event)
    }

    socket.onclose = (event) => {
      if (ws !== socket) {
        return
      }
      ws = null
      if (closedByUser) {
        return
      }
      onStatus("offline")
      if (event.code === 1008 || event.code === 4009) {
        closedByUser = true
        if (onFatal !== undefined) {
          onFatal(event.reason || "Соединение закрыто сервером", event.code)
        }
        return
      }
      const delay = RECONNECT_DELAYS[Math.min(failCount, RECONNECT_DELAYS.length - 1)]
      failCount += 1
      reconnectTimer = setTimeout(connect, delay)
    }

    socket.onerror = () => {}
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

  const sendUpdate = (clientId, update, updateId) => {
    const message = { type: "update", clientId, update }
    if (typeof updateId === "string") {
      message.updateId = updateId
    }
    if (send(message)) {
      trackSent(message)
    } else {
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
  const hasPendingUpdates = () => queue.length > 0 || unacked.size > 0 || (ws?.bufferedAmount ?? 0) > 0
  const queuedUpdates = () => queue.map((message) => message.update)
  const pendingItems = () => [...queue, ...unacked.values()].map((message) => ({ update: message.update, updateId: message.updateId }))

  return { connect, close, sendUpdate, sendPresence, isOpen, hasPendingUpdates, queuedUpdates, pendingItems }
}
