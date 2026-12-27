// Снимок документа для ускорения входа: сначала локальный кэш (IndexedDB),
// при его отсутствии — доверенный компактный снимок с сервера (первый вход
// не скачивает всю историю). Серверный журнал остаётся единственным источником
// истины: хвост всегда догружается с сервера от seq снимка. Клиентские снимки
// серверу не отправляются. При любой ошибке (нет IndexedDB, старый сервер без
// /snapshot, offline, несовместимый формат) — молча полная история, как раньше.
import { getSnapshot } from "./api.js"

const DB_NAME = "sync-history"
const STORE = "snapshots"

const openDb = () => new Promise((resolve, reject) => {
  const request = indexedDB.open(DB_NAME, 1)
  request.onupgradeneeded = () => {
    if (!request.result.objectStoreNames.contains(STORE)) {
      request.result.createObjectStore(STORE)
    }
  }
  request.onsuccess = () => resolve(request.result)
  request.onerror = () => reject(request.error)
  request.onblocked = () => reject(new Error("IndexedDB blocked"))
})

const loadLocalSnapshot = async (roomId) => {
  if (typeof indexedDB === "undefined") {
    return null
  }
  let db = null
  try {
    db = await openDb()
    const record = await new Promise((resolve, reject) => {
      const request = db.transaction(STORE, "readonly").objectStore(STORE).get(roomId)
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => reject(request.error)
    })
    if (
      record === null || record === undefined ||
      typeof record.seq !== "number" || !Number.isInteger(record.seq) || record.seq < 0 ||
      typeof record.data !== "string" || record.data.length === 0
    ) {
      return null
    }
    return record
  } catch {
    return null
  } finally {
    if (db !== null) {
      try { db.close() } catch { /* ignore */ }
    }
  }
}

// доверенный снимок с сервера: только чтение, seq/data валидируются по форме;
// если клиентский Loro не сможет импортировать блоб, вызывающий (app.js)
// отбросит его и загрузит полную историю — потеря данных невозможна
const loadServerSnapshot = async (roomId) => {
  try {
    const { snapshot } = await getSnapshot(roomId)
    if (
      snapshot !== null && typeof snapshot === "object" &&
      typeof snapshot.seq === "number" && Number.isInteger(snapshot.seq) && snapshot.seq > 0 &&
      typeof snapshot.data === "string" && snapshot.data.length > 0
    ) {
      return { seq: snapshot.seq, data: snapshot.data }
    }
  } catch {
    // старый сервер (404), нет сессии, offline — полная история как раньше
  }
  return null
}

export const loadSnapshot = async (roomId) => {
  const local = await loadLocalSnapshot(roomId)
  if (local !== null) {
    return local
  }
  return loadServerSnapshot(roomId)
}

export const saveSnapshot = async (roomId, seq, data) => {
  if (typeof indexedDB === "undefined" || typeof data !== "string" || data.length === 0) {
    return
  }
  let db = null
  try {
    db = await openDb()
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite")
      tx.objectStore(STORE).put({ seq, data }, roomId)
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error)
      tx.onabort = () => reject(tx.error)
    })
  } catch {
    // кэш best-effort: переполнение квоты/приватный режим не ломают вход
  } finally {
    if (db !== null) {
      try { db.close() } catch { /* ignore */ }
    }
  }
}
