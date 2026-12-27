import { createRoom, getGitHubUser, getHistory } from "./api.js"
import { createConnection } from "./ws.js"
import { createPoller } from "./polling.js"
import { createPresence } from "./presence.js"
import {
  initLoro,
  createDoc,
  applyUpdate,
  commit,
  onLocalUpdates,
  onRemoteTextChanges,
} from "./loro.js"
import { createEditor } from "./editor.js"
import { createGitHubActions } from "./github.js"
import { askJoinName, hideError, setRoom, setStatus, setUsers, showError } from "./ui.js"
import { bindRooms, lastRoom, takeSwitch } from "./rooms.js"
import { loadSnapshot, saveSnapshot } from "./history-cache.js"
import { parseRoomId, fromBase64, toBase64, randomClientId, readPreference, savePreference, sleep } from "./utils.js"

// крупная страница истории: меньше последовательных round-trip при входе
// (серверный максимум HISTORY_MAX_LIMIT = 1000)
const HISTORY_PAGE_LIMIT = 1000
// батчинг коммитов: набор текста не создаёт апдейт на каждое нажатие
const COMMIT_DEBOUNCE_MS = 80

const wsUrl = (roomId) => {
  const protocol = window.location.protocol === "https:" ? "wss://" : "ws://"
  return protocol + window.location.host + "/ws/" + encodeURIComponent(roomId)
}

// единичный сбой /github/me не должен отключать запоминание комнат:
// повторяем запрос, при сетевой ошибке берём последний известный login
const fetchUser = async () => {
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const user = await getGitHubUser()
      savePreference("sync_login", user.login)
      return user
    } catch (error) {
      if (error && error.status === 401) {
        savePreference("sync_login", null)
        return null
      }
      if (attempt === 0) {
        await sleep(500)
      }
    }
  }
  const login = readPreference("sync_login")
  return login ? { login } : null
}

// неотправленные правки храним в localStorage: они переживают закрытие вкладки
// и повторный вход (sessionStorage после закрытия вкладки пропадает). Ключ
// разделён по пользователю, комнате и вкладке — разные вкладки не перетирают
// черновики друг друга, чужие правки не отправляются от имени другого входа.
const pendingPrefix = (login) => "sync_pending:" + (login || "anon") + ":"

let cachedTabId = null
const tabId = () => {
  if (cachedTabId !== null) {
    return cachedTabId
  }
  try {
    // идентификатор вкладки живёт в sessionStorage: перезагрузка его сохраняет,
    // новая вкладка получает новый — её черновики хранятся отдельно
    cachedTabId = sessionStorage.getItem("sync_tab_id")
    if (!cachedTabId) {
      cachedTabId = randomClientId()
      sessionStorage.setItem("sync_tab_id", cachedTabId)
    }
  } catch {
    cachedTabId = randomClientId()
  }
  return cachedTabId
}

const pendingKey = (login, roomId) => pendingPrefix(login) + roomId + ":" + tabId()

const loadPending = (login, roomId) => {
  const updates = []
  try {
    const prefix = pendingPrefix(login) + roomId + ":"
    const ownKey = pendingKey(login, roomId)
    const orphanKeys = []
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i)
      if (key !== null && key.startsWith(prefix) && key !== ownKey) {
        orphanKeys.push(key)
      }
    }
    // черновики закрытых вкладок этого пользователя в этой комнате подхватываем,
    // чтобы правки не потерялись при повторном входе в новой вкладке
    for (const key of [ownKey, ...orphanKeys]) {
      const saved = JSON.parse(localStorage.getItem(key))
      if (Array.isArray(saved)) {
        for (const update of saved) {
          if (typeof update === "string" && !updates.includes(update)) {
            updates.push(update)
          }
        }
      }
    }
    for (const key of orphanKeys) {
      localStorage.removeItem(key)
    }
    if (updates.length > 0) {
      localStorage.setItem(ownKey, JSON.stringify(updates))
    }
  } catch {
  }
  return updates
}

const savePending = (login, roomId, updates) => {
  try {
    if (updates.length > 0) {
      localStorage.setItem(pendingKey(login, roomId), JSON.stringify(updates))
    } else {
      // подтверждённые (отправленные) правки убираются из хранилища
      localStorage.removeItem(pendingKey(login, roomId))
    }
  } catch {
  }
}

// правки могли остаться и в другой комнате этого пользователя (после переключения)
const hasStoredPending = (login) => {
  try {
    const prefix = pendingPrefix(login)
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i)
      if (key !== null && key.startsWith(prefix)) {
        return true
      }
    }
  } catch {
  }
  return false
}

const start = async () => {
  try {
    const [user] = await Promise.all([fetchUser(), initLoro()])
    let roomId = parseRoomId() ?? lastRoom(user?.login)
    if (roomId === null) {
      roomId = (await createRoom()).roomId
    }
    window.history.replaceState(null, "", "/room/" + encodeURIComponent(roomId))
    setRoom(roomId)
    hideError()

    let { doc, text } = createDoc(null)

    // коммиты батчатся: правки применяются к Loro сразу, отправка/фиксация
    // откладывается до конца короткого окна набора; принудительный сброс —
    // перед экспортом, сменой комнаты и уходом со страницы
    let commitTimer = null
    const flushCommit = () => {
      if (commitTimer !== null) {
        clearTimeout(commitTimer)
        commitTimer = null
      }
      commit(doc)
    }
    const scheduleCommit = () => {
      if (commitTimer === null) {
        commitTimer = setTimeout(() => {
          commitTimer = null
          commit(doc)
        }, COMMIT_DEBOUNCE_MS)
      }
    }

    // снимок для локального кэша истории; если версия Loro не умеет export,
    // кэш просто не используется (полная загрузка с сервера, как раньше)
    const exportSnapshot = () => {
      try {
        if (typeof doc.export !== "function") {
          return null
        }
        const bytes = doc.export({ mode: "snapshot" })
        return bytes && bytes.length > 0 ? toBase64(bytes) : null
      } catch (error) {
        console.warn("Snapshot export failed", error)
        return null
      }
    }

    const name = takeSwitch(user?.login, roomId) ?? await askJoinName(user?.login)

    const editorEl = document.querySelector("[data-editor]")
    const editorWrapEl = document.querySelector(".editor-wrap")

    let lastSeq = 0
    let fatalClosed = false
    let catchingUp = false
    const importEntry = (entry) => {
      const imported = applyUpdate(doc, fromBase64(entry.update))
      if (imported && entry.seq > lastSeq) {
        lastSeq = entry.seq
      }
    }
    // повторные доставки (пересечение HTTP-истории, WS и long-poll) не
    // декодируются и не импортируются заново
    const applyIncoming = (entry) => {
      if (entry.seq <= lastSeq) {
        return
      }
      importEntry(entry)
    }

    // пропуск в порядке seq (апдейт с меньшим seq мог не дойти): догружаем
    // историю от текущего watermark, применение Loro идемпотентно.
    // importEntry без дедупликации: запоздавшие апдейты с seq < lastSeq
    // (закрытая дыра) обязаны примениться, Loro сам отбросит дубликаты
    const catchUp = async () => {
      if (catchingUp) {
        return
      }
      catchingUp = true
      try {
        let after = lastSeq
        while (true) {
          const history = await getHistory(roomId, after, HISTORY_PAGE_LIMIT)
          if (history.updates.length === 0) {
            break
          }
          for (const entry of history.updates) {
            importEntry(entry)
          }
          after = history.updates[history.updates.length - 1].seq
        }
      } catch (error) {
        console.warn("History catch-up failed", error)
      } finally {
        catchingUp = false
      }
    }

    // локальный кэш снимка: повторный вход пропускает уже применённую историю.
    // сервер остаётся источником истины — хвост догружается от seq снимка
    let cached = await loadSnapshot(roomId)
    if (cached !== null && applyUpdate(doc, fromBase64(cached.data))) {
      lastSeq = cached.seq
    } else {
      cached = null
    }

    let after = lastSeq
    while (true) {
      // первый запрос от seq 0 сохраняет прежний формат URL (history?after=0,
      // байт-в-байт как без limit) — совместимость с существующими проверками;
      // дальнейшие страницы грузятся крупно (меньше round-trip)
      const history = await getHistory(roomId, after, after === 0 ? undefined : HISTORY_PAGE_LIMIT)
      if (cached !== null && lastSeq > history.lastSeq) {
        // кэш опережает сервер (комната очищена/пересоздана): полный перезапуск
        ;({ doc, text } = createDoc(null))
        lastSeq = 0
        after = 0
        cached = null
        continue
      }
      if (history.updates.length === 0) {
        break
      }
      for (const entry of history.updates) {
        applyIncoming(entry)
      }
      after = history.updates[history.updates.length - 1].seq
    }
    const initialSnapshot = exportSnapshot()
    if (initialSnapshot !== null) {
      saveSnapshot(roomId, lastSeq, initialSnapshot)
    }
    editorWrapEl.hidden = false
    const editor = createEditor(editorEl, {
      doc,
      onLocalChange: (edits) => {
        for (const edit of edits) {
          if (edit.removedText.length > 0) {
            text.delete(edit.offset, edit.removedText.length)
          }
          if (edit.insertedText.length > 0) {
            text.insert(edit.offset, edit.insertedText)
          }
        }
        scheduleCommit()
      },
    })
    editor.setText(text.toString())
    const unsubscribeRemoteChanges = onRemoteTextChanges(doc, editor.applyRemoteDelta)

    const poller = createPoller({
      roomId,
      getAfter: () => lastSeq,
      onUpdates: (updates) => {
        for (const entry of updates) {
          applyIncoming(entry)
        }
      },
    })

    let connection = null
    const presence = createPresence({
      roomId,
      name,
      sendWs: (clientId, user) => {
        if (connection !== null) {
          connection.sendPresence(clientId, user)
        }
      },
      isWsOpen: () => connection !== null && connection.isOpen(),
      onUsers: setUsers,
    })

    connection = createConnection({
      url: wsUrl(roomId),
      initialUpdates: loadPending(user?.login, roomId),
      onQueueChange: (updates) => savePending(user?.login, roomId, updates),
      buildHello: () => ({
        type: "hello",
        roomId,
        clientId: presence.clientId,
        user: presence.user,
        lastSeq,
        // свои апдейты уже применены локально: нужно подтверждение seq,
        // а не эхо тела (старый сервер просто пришлёт полное эхо — совместимо)
        ackOnly: true,
      }),
      onHistory: (updates) => {
        for (const entry of updates) {
          applyIncoming(entry)
        }
      },
      onUpdate: (message) => {
        if (message.seq > lastSeq + 1) {
          catchUp()
        }
        if (message.clientId === presence.clientId) {
          if (message.seq > lastSeq) {
            lastSeq = message.seq
          }
          return
        }
        applyIncoming(message)
      },
      onPresenceList: (users) => {
        setUsers(users)
      },
      onFatal: (reason) => {
        // тупика больше нет: правки сохранены локально и уйдут после
        // повторного входа/обновления; можно перейти в другую комнату
        fatalClosed = true
        poller.stop()
        presence.stop()
        setStatus("offline")
        github.showLogin()
        showError(reason + ". Правки сохранены и будут отправлены после повторного входа или обновления страницы.")
      },
      onStatus: (status) => {
        if (status === "online") {
          poller.stop()
          setStatus("online")
        } else {
          poller.start()
          if (status === "offline") {
            setStatus("polling")
          } else {
            setStatus("connecting")
          }
        }
      },
    })

    // после фатального закрытия синхронизация не наступит: очередь сохранена
    // локально для этой комнаты, смена комнаты и импорт не блокируются навсегда;
    // перед проверкой сбрасываем отложенный коммит, чтобы правки попали в очередь
    const hasUnsyncablePending = () => {
      flushCommit()
      return connection.hasPendingUpdates() && !fatalClosed
    }

    bindRooms({
      login: user?.login,
      roomId,
      name,
      hasPendingUpdates: hasUnsyncablePending,
      onError: showError,
    })

    const github = createGitHubActions({
      roomId,
      getText: () => {
        flushCommit()
        return text.toString()
      },
      hasPendingUpdates: hasUnsyncablePending,
      onError: showError,
    })
    github.refresh(user).catch((error) => console.warn("GitHub refresh failed", error))

    const unsubscribeLocalUpdates = onLocalUpdates(doc, (bytes) => {
      connection.sendUpdate(presence.clientId, toBase64(bytes))
    })

    connection.connect()
    presence.start()
    editor.setReadOnly(false)
    editor.focus()

    // событие "changes" редактора батчится и может дойти с задержкой: при уходе
    // со страницы сверяем текст редактора с Loro, чтобы последняя пачка правок
    // гарантированно попала в коммит и сохранилась, а не потерялась. Если текст
    // уже совпадает (событие дошло), сверка — no-op и дубликатов не создаёт.
    const syncEditorText = () => {
      const editorText = editor.getText()
      const docText = text.toString()
      if (editorText === docText) {
        return
      }
      let start = 0
      const maxPrefix = Math.min(editorText.length, docText.length)
      while (start < maxPrefix && editorText[start] === docText[start]) {
        start += 1
      }
      let docEnd = docText.length
      let editorEnd = editorText.length
      while (docEnd > start && editorEnd > start && docText[docEnd - 1] === editorText[editorEnd - 1]) {
        docEnd -= 1
        editorEnd -= 1
      }
      if (docEnd > start) {
        text.delete(start, docEnd - start)
      }
      if (editorEnd > start) {
        text.insert(start, editorText.slice(start, editorEnd))
      }
    }

    // предупреждаем о несохранённых правках; очистка только при реальном
    // уходе со страницы (pagehide), чтобы отмена закрытия не ломала редактор
    window.addEventListener("beforeunload", (event) => {
      syncEditorText()
      flushCommit()
      if (connection.hasPendingUpdates() || hasStoredPending(user?.login)) {
        event.preventDefault()
        event.returnValue = ""
      }
    })
    window.addEventListener("pagehide", () => {
      // соединение закрываем до сброса коммита: последняя пачка правок попадает
      // в очередь и сохраняется в localStorage, а не уходит в закрывающийся
      // сокет без подтверждения seq (иначе она потерялась бы при уходе со страницы)
      connection.close()
      syncEditorText()
      flushCommit()
      const snapshot = exportSnapshot()
      if (snapshot !== null) {
        saveSnapshot(roomId, lastSeq, snapshot)
      }
      editor.disposeLanguage()
      unsubscribeRemoteChanges()
      unsubscribeLocalUpdates()
      presence.stop()
    })
  } catch (error) {
    console.error(error)
    const message = error === null || error === undefined ? "Неизвестная ошибка" : String(error.message || error)
    showError("Не удалось запустить редактор: " + message)
  }
}

window.addEventListener("pageshow", event => {
  if (event.persisted) window.location.reload()
})

start()
