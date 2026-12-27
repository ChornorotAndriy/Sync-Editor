const MAX_BATCH = 32
const MAX_BATCH_BYTES = 64 * 1024
const MAX_PENDING = 64
const MAX_BUFFERED = 256 * 1024
const encoder = new TextEncoder()
const BATCH_HEADER_BYTES = JSON.stringify({ type: "submitBatch", updates: [] }).length
const RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 15000]

export const createConnection = ({ url, buildHello, onHistory, onUpdate, onBatch, onGap, onPresenceList, onStatus, onFatal, initialUpdates = [], onQueueChange, durableQueue = false }) => {
  let ws = null
  let closedByUser = false
  let reconnectTimer = null
  let failCount = 0
  let hello = null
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

  let negotiated = false
  let waitingForHistory = false
  let drainTimer = null

  const flushQueue = () => {
    if (waitingForHistory || ws?.readyState !== WebSocket.OPEN) {
      return
    }
    let sent = 0
    while (sent < queue.length && unacked.size < MAX_PENDING) {
      if (ws.bufferedAmount > MAX_BUFFERED) {
        if (drainTimer === null) {
          drainTimer = setTimeout(() => {
            drainTimer = null
            flushQueue()
          }, 25)
        }
        break
      }
      const head = queue[sent]
      let payload = head
      let count = 1
      if (negotiated && head.updateId && sent + 1 < queue.length) {
        const limit = Math.min(MAX_BATCH, queue.length - sent)
        if (MAX_PENDING - unacked.size < limit) {
          break
        }
        const updates = []
        let size = BATCH_HEADER_BYTES
        for (let i = sent; i < sent + limit; i++) {
          const item = queue[i]
          if (!item.updateId) {
            break
          }
          const entry = { update: item.update, updateId: item.updateId }
          size += (updates.length ? 1 : 0) + encoder.encode(JSON.stringify(entry)).length
          if (size > MAX_BATCH_BYTES) {
            break
          }
          updates.push(entry)
        }
        if (updates.length > 1) {
          payload = { type: "submitBatch", updates }
          count = updates.length
        }
      }
      if (!send(payload)) {
        break
      }
      for (let i = 0; i < count; i++) {
        trackSent(queue[sent++])
      }
    }
    if (sent > 0) {
      queue.splice(0, sent)
      if (!durableQueue || queue.length === 0) {
        notifyQueue()
      }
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

  const acknowledge = (item) => {
    if (hello?.clientId !== undefined && item.clientId !== hello.clientId) {
      return
    }
    if (typeof item.updateId === "string") {
      unacked.delete(item.updateId)
    } else if (typeof item.update === "string") {
      for (const [id, pending] of unacked) {
        if (pending.update === item.update) {
          unacked.delete(id)
          break
        }
      }
    }
  }

  const recover = () => {
    onGap?.()
    if (unacked.size > 0) {
      ws?.close()
    }
  }

  const receiveBatch = (message) => {
    if (!onBatch || !hello?.receiveBatchV1) {
      return
    }
    if (hello.generation && message.generation !== hello.generation) {
      close()
      onFatal?.("комната пересоздана", 4009)
      return
    }
    const items = message.updates
    if (!Array.isArray(items) || items.length === 0 || items.length > MAX_BATCH) {
      recover()
      return
    }
    let previous = 0
    for (const item of items) {
      const receipt = item?.clientId === hello.clientId && unacked.has(item?.updateId)
      const hasBody = typeof item?.update === "string" && item.update.length > 0
      if (!item || item.type !== "update" || !Number.isSafeInteger(item.seq) ||
          item.seq <= previous || typeof item.clientId !== "string" ||
          (item.updateId !== undefined && typeof item.updateId !== "string") ||
          (!hasBody && !(item.update === undefined && receipt))) {
        recover()
        return
      }
      previous = item.seq
    }
    if (onBatch(items) === false) {
      if (unacked.size > 0) {
        ws?.close()
      }
      return
    }
    items.forEach(acknowledge)
    flushQueue()
  }

  const handleMessage = (event) => {
    let message = null
    try {
      message = JSON.parse(event.data)
    } catch (error) {
      console.error("Bad WS message", error)
      recover()
      return
    }
    if (message?.type === "updates") {
      receiveBatch(message)
    } else if (message?.type === "history") {
      negotiated = hello?.receiveBatchV1 === true && message.acceptBatchV1 === true
      waitingForHistory = false
      onHistory(message.updates || [])
      flushQueue()
    } else if (message?.type === "update") {
      acknowledge(message)
      onUpdate(message)
      flushQueue()
    } else if (message?.type === "presence-list") {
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
      hello = buildHello()
    send(hello)
      if (unacked.size > 0) {
      queue.unshift(...unacked.values())
      unacked.clear()
    }
    negotiated = false
    waitingForHistory = hello.receiveBatchV1 === true && queue.length > 1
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
    clearTimeout(drainTimer)
    drainTimer = null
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
    if (!waitingForHistory && queue.length === 0 && unacked.size < MAX_PENDING &&
        !(ws?.bufferedAmount > MAX_BUFFERED) && send(message)) {
      trackSent(message)
      return
    }
    queue.push(message)
    queueChanged()
    flushQueue()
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
