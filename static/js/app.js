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
import * as loroModule from "./loro.js"
import { createEditor } from "./editor.js"
import { createGitHubActions } from "./github.js"
import { askJoinName, hideError, setRoom, setStatus, setUsers, showError } from "./ui.js"
import { bindRooms, lastRoom, takeSwitch } from "./rooms.js"
import { loadSnapshotWithSource, saveSnapshot } from "./history-cache.js"
import { loadDrafts, saveDraft, removeDraft, removeDraftByUpdate, hasDrafts } from "./drafts.js"
import { parseRoomId, fromBase64, toBase64, randomClientId, readPreference, savePreference, sleep } from "./utils.js"

// крупная страница истории: меньше последовательных round-trip при входе
// (серверный максимум HISTORY_MAX_LIMIT = 1000)
const HISTORY_PAGE_LIMIT = 1000
// батчинг коммитов: набор текста не создаёт апдейт на каждое нажатие
const COMMIT_DEBOUNCE_MS = 80
const CATCH_UP_RETRY_MS = 2000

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

const liveKey = (tab) => "sync_live:" + tab

const loadPending = (login, roomId) => {
  const updates = []
  const seen = new Set()
  try {
    localStorage.removeItem(liveKey(tabId()))
    const prefix = pendingPrefix(login) + roomId + ":"
    const ownKey = pendingKey(login, roomId)
    const orphanKeys = []
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i)
      if (key !== null && key.startsWith(prefix) && key !== ownKey) {
        if (localStorage.getItem(liveKey(key.slice(prefix.length))) !== null) {
          continue
        }
        orphanKeys.push(key)
      }
    }
    // черновики закрытых вкладок этого пользователя в этой комнате подхватываем,
    // чтобы правки не потерялись при повторном входе в новой вкладке
    for (const key of [ownKey, ...orphanKeys]) {
      const saved = JSON.parse(localStorage.getItem(key))
      if (Array.isArray(saved)) {
        for (const update of saved) {
          if (typeof update === "string" && !seen.has(update)) {
            seen.add(update)
            updates.push(update)
          }
        }
      }
    }
    if (updates.length > 0) {
      localStorage.setItem(ownKey, JSON.stringify(updates))
    }
    for (const key of orphanKeys) {
      localStorage.removeItem(key)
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

const roomGenKey = (login, roomId) => "sync_room_gen:" + (login || "anon") + ":" + roomId

// объединение старого формата (очередь вкладки) и устойчивых записей по каждой
// правке: устойчивые записи живут до подтверждения updateId сервером, поэтому
// отправленные, но не подтверждённые правки не теряются при перезагрузке.
// черновики изолированы по поколению комнаты: записи прежнего поколения не
// отправляются в пересозданную комнату и не удаляются
const restoreDrafts = (login, roomId, generation) => {
  const legacy = loadPending(login, roomId)
  const drafts = loadDrafts(login, roomId)
  let knownGen = null
  try {
    knownGen = localStorage.getItem(roomGenKey(login, roomId))
  } catch {
  }
  const recreated = generation !== null && knownGen !== null && knownGen !== generation
  const seen = new Set()
  const result = []
  const quarantined = []
  for (const draft of drafts) {
    if (seen.has(draft.update)) {
      continue
    }
    seen.add(draft.update)
    const draftGen = typeof draft.generation === "string" ? draft.generation : null
    if (generation === null || draftGen === generation) {
      result.push(draft)
    } else if (draftGen === null && !recreated) {
      saveDraft(login, roomId, draft.id, draft.update, generation)
      result.push({ id: draft.id, update: draft.update, generation })
    } else {
      quarantined.push(draft)
    }
  }
  for (const update of legacy) {
    if (seen.has(update)) {
      continue
    }
    seen.add(update)
    const id = randomClientId()
    if (recreated) {
      saveDraft(login, roomId, id, update, knownGen)
      quarantined.push({ id, update })
    } else {
      saveDraft(login, roomId, id, update, generation ?? undefined)
      result.push({ id, update })
    }
  }
  if (generation !== null) {
    try {
      localStorage.setItem(roomGenKey(login, roomId), generation)
    } catch {
    }
  }
  return { drafts: result, quarantined }
}

let tryResume = null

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

    // имя спрашивается параллельно с загрузкой истории: пока пользователь
    // вводит имя, документ уже готовится к показу
    const nameTask = Promise.resolve(takeSwitch(user?.login, roomId) ?? askJoinName(user?.login))

    const editorEl = document.querySelector("[data-editor]")
    const editorWrapEl = document.querySelector(".editor-wrap")

    let lastSeq = 0
    let fatalClosed = false
    let catchingUp = false
    let catchUpAgain = false
    let catchUpTimer = null
    // нижняя граница известной дыры в seq: снимок с дырой фиксировать нельзя
    let gapFrom = null
    let generation = null
    let docDirty = true
    let cached = null
    let cachedLocal = false

    const applyBatchBytes = (bytesList) => {
      if (bytesList.length === 0) {
        return true
      }
      if (typeof loroModule.applyUpdates === "function") {
        try {
          return loroModule.applyUpdates(doc, bytesList)
        } catch {
          return false
        }
      }
      let ok = true
      for (const bytes of bytesList) {
        if (!applyUpdate(doc, bytes)) {
          ok = false
        }
      }
      return ok
    }

    const importEntry = (entry) => {
      const imported = applyUpdate(doc, fromBase64(entry.update))
      if (imported) {
        docDirty = true
        if (entry.seq > lastSeq) {
          lastSeq = entry.seq
        }
      }
    }

    // пакетный импорт страницы истории; при неудаче — поштучный откат, чтобы
    // частичный сбой не продвигал watermark дальше непроимпортированных записей
    const importBatch = (entries) => {
      if (entries.length === 0) {
        return
      }
      let bytesList = null
      try {
        bytesList = entries.map((entry) => fromBase64(entry.update))
      } catch {
        bytesList = null
      }
      if (bytesList !== null && applyBatchBytes(bytesList)) {
        for (const entry of entries) {
          if (entry.seq > lastSeq) {
            lastSeq = entry.seq
          }
        }
        docDirty = true
        return
      }
      for (const entry of entries) {
        importEntry(entry)
      }
    }

    // повторные доставки (пересечение HTTP-истории, WS и long-poll) не
    // декодируются и не импортируются заново; пока дыра открыта, запоздавшие
    // записи с seq <= lastSeq обязаны примениться (Loro отбросит дубликаты)
    const applyIncoming = (entry) => {
      if (entry.seq <= (gapFrom ?? lastSeq)) {
        return
      }
      importEntry(entry)
    }
    const applyIncomingBatch = (entries) => {
      const floor = gapFrom ?? lastSeq
      importBatch(entries.filter((entry) => entry.seq > floor))
    }

    const noteGap = () => {
      if (gapFrom === null || lastSeq < gapFrom) {
        gapFrom = lastSeq
      }
      catchUp()
    }

    // пропуск в порядке seq (апдейт с меньшим seq мог не дойти): догружаем
    // историю от нижней границы дыры, применение Loro идемпотентно.
    // importBatch без дедупликации: запоздавшие апдейты с seq < lastSeq
    // (закрытая дыра) обязаны примениться, Loro сам отбросит дубликаты.
    // дыра, замеченная во время догрузки, запускает ещё один проход; сбой
    // сети не оставляет дыру навсегда — повтор по таймеру
    const catchUp = async () => {
      if (catchingUp) {
        catchUpAgain = true
        return
      }
      catchingUp = true
      try {
        do {
          catchUpAgain = false
          let after = gapFrom ?? lastSeq
          while (true) {
            const history = await getHistory(roomId, after, HISTORY_PAGE_LIMIT)
            if (
              typeof history.generation === "string" && generation !== null &&
              history.generation !== generation
            ) {
              // комната пересоздана: разные поколения не смешиваем; черновики
              // устойчивы и переживут перезагрузку, вход начнётся с чистого листа
              syncEditorText()
              flushCommit()
              window.location.reload()
              return
            }
            if (history.updates.length === 0) {
              break
            }
            importBatch(history.updates)
            const nextAfter = history.updates[history.updates.length - 1].seq
            if (nextAfter <= after) {
              break
            }
            after = nextAfter
          }
          if (!catchUpAgain) {
            gapFrom = null
          }
        } while (catchUpAgain)
      } catch (error) {
        console.warn("History catch-up failed", error)
        if (catchUpTimer === null) {
          catchUpTimer = setTimeout(() => {
            catchUpTimer = null
            catchUp()
          }, CATCH_UP_RETRY_MS)
        }
      } finally {
        catchingUp = false
      }
    }

    // локальный кэш снимка: повторный вход пропускает уже применённую историю.
    // сервер остаётся источником истины — хвост догружается от seq снимка.
    // поколение комнаты из заголовка сравнивается до показа документа:
    // несовпадение (или отсутствие поколения у кэша) отвергает старое состояние
    const historyTask = (async () => {
      const loaded = await loadSnapshotWithSource(roomId)
      cached = loaded.snapshot
      cachedLocal = loaded.local
      if (cached !== null && applyUpdate(doc, fromBase64(cached.data))) {
        lastSeq = cached.seq
        docDirty = false
      } else {
        cached = null
        docDirty = true
      }

      let after = lastSeq
      while (true) {
        // первый запрос от seq 0 сохраняет прежний формат URL (history?after=0,
        // байт-в-байт как без limit) — совместимость с существующими проверками;
        // дальнейшие страницы грузятся крупно (меньше round-trip)
        const history = await getHistory(roomId, after, after === 0 ? undefined : HISTORY_PAGE_LIMIT)
        const gen = typeof history.generation === "string" ? history.generation : null
        if (
          gen !== null &&
          ((cached !== null && cached.generation !== gen) || (generation !== null && generation !== gen))
        ) {
          // комната пересоздана, в том числе между страницами истории:
          // документы разных поколений не смешиваем, начинаем с чистого листа
          ;({ doc, text } = createDoc(null))
          lastSeq = 0
          after = 0
          cached = null
          generation = gen
          docDirty = true
          continue
        }
        if (gen !== null) {
          generation = gen
        }
        if (cached !== null && lastSeq > history.lastSeq) {
          // кэш опережает сервер (комната очищена/пересоздана): полный перезапуск
          ;({ doc, text } = createDoc(null))
          lastSeq = 0
          after = 0
          cached = null
          docDirty = true
          continue
        }
        if (history.updates.length === 0) {
          break
        }
        applyIncomingBatch(history.updates)
        const nextAfter = history.updates[history.updates.length - 1].seq
        if (nextAfter <= after) {
          break
        }
        after = nextAfter
      }
    })()

    const [name] = await Promise.all([nameTask, historyTask])

    // черновики возвращаются в локальный документ до подписок и отрисовки:
    // иначе неотправленные правки исчезли бы из редактора до подтверждения
    const { drafts: pendingDrafts, quarantined } = restoreDrafts(user?.login, roomId, generation)
    if (quarantined.length > 0) {
      showError("Комната была пересоздана: " + quarantined.length + " несохранённых правок прежней версии комнаты не отправлены автоматически и сохранены локально отдельно.")
    }
    if (pendingDrafts.length > 0) {
      const bytesList = []
      for (const draft of pendingDrafts) {
        try {
          bytesList.push(fromBase64(draft.update))
        } catch {
        }
      }
      if (!applyBatchBytes(bytesList)) {
        for (const bytes of bytesList) {
          applyUpdate(doc, bytes)
        }
      }
      if (bytesList.length > 0) {
        docDirty = true
      }
    }

    // одна запись после валидации поколения через историю: при наличии хвоста
    // или черновиков фиксируется только итоговая версия; серверный снимок без
    // изменений кладётся в кэш как есть (без лишнего экспорта); актуальный
    // локальный кэш без изменений не экспортируется и не перезаписывается;
    // состояние с известной дырой в seq не фиксируется
    if (gapFrom === null) {
      if (docDirty) {
        const initialSnapshot = exportSnapshot()
        if (initialSnapshot !== null) {
          saveSnapshot(roomId, lastSeq, initialSnapshot, generation ?? undefined)
          docDirty = false
        }
      } else if (cached !== null && !cachedLocal) {
        await saveSnapshot(roomId, cached.seq, cached.data, cached.generation ?? generation ?? undefined)
      }
    }
    editorWrapEl.hidden = false
    const editor = createEditor(editorEl, {
      doc,
      onLocalChange: (edits) => {
        docDirty = true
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
    const unsubscribeRemoteChanges = onRemoteTextChanges(doc, (delta) => {
      try {
        editor.applyRemoteDelta(delta)
      } catch {
        // сбой применения удалённой дельты не должен оставлять редактор со
        // старым текстом: иначе сверка при уходе со страницы вернула бы в
        // документ текст, уже удалённый коллегой
        editor.setText(text.toString())
      }
    })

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
        docDirty = true
      }
      if (editorEnd > start) {
        text.insert(start, editorText.slice(start, editorEnd))
        docDirty = true
      }
    }

    const poller = createPoller({
      roomId,
      getAfter: () => lastSeq,
      onUpdates: (updates) => {
        if (updates.length > 0 && updates[0].seq > lastSeq + 1) {
          noteGap()
        }
        applyIncomingBatch(updates)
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
      initialUpdates: pendingDrafts.map((draft) => ({ update: draft.update, updateId: draft.id })),
      // каждая правка уже сохранена отдельной устойчивой записью до отправки:
      // очередь не сериализуется целиком на каждый офлайн-батч
      durableQueue: true,
      onQueueChange: (updates) => savePending(user?.login, roomId, updates),
      buildHello: () => {
        const hello = {
          type: "hello",
          roomId,
          clientId: presence.clientId,
          user: presence.user,
          lastSeq,
          // свои апдейты уже применены локально: нужно подтверждение seq,
          // а не эхо тела (старый сервер просто пришлёт полное эхо — совместимо)
          ackOnly: true,
        }
        if (generation !== null) {
          hello.generation = generation
        }
        return hello
      },
      onHistory: (updates) => {
        if (updates.length > 0 && updates[0].seq > lastSeq + 1) {
          noteGap()
        }
        applyIncomingBatch(updates)
      },
      onUpdate: (message) => {
        if (message.seq > lastSeq + 1) {
          noteGap()
        }
        if (message.clientId === presence.clientId) {
          if (message.seq > lastSeq) {
            lastSeq = message.seq
          }
          // устойчивая запись убирается только после подтверждения сервером
          if (typeof message.updateId === "string") {
            removeDraft(user?.login, roomId, message.updateId)
          } else if (typeof message.update === "string") {
            removeDraftByUpdate(user?.login, roomId, message.update)
          }
          return
        }
        applyIncoming(message)
      },
      onPresenceList: (users) => {
        setUsers(users)
      },
      onFatal: (reason, code) => {
        if (code === 4009) {
          // комната пересоздана под нами: не переподключаемся с теми же данными.
          // очередь старого поколения уже сохранена устойчивыми записями;
          // перезаход получит новое поколение и изолирует старые черновики
          poller.stop()
          presence.stop()
          syncEditorText()
          flushCommit()
          for (const item of connection.pendingItems()) {
            if (typeof item.updateId === "string") {
              saveDraft(user?.login, roomId, item.updateId, item.update, generation ?? undefined)
            }
          }
          window.location.reload()
          return
        }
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
      const update = toBase64(bytes)
      const updateId = randomClientId()
      // запись на диск до отправки: правка переживает разрыв даже при OPEN,
      // закрытие вкладки и смену комнаты; уборка — только по подтверждению
      saveDraft(user?.login, roomId, updateId, update, generation ?? undefined)
      connection.sendUpdate(presence.clientId, update, updateId)
    })

    connection.connect()
    presence.start()
    editor.setReadOnly(false)
    editor.focus()

    // возвращение из bfcache: состояние страницы живо (подписки не сняты на
    // pagehide c persisted), достаточно переподключиться и догрузить хвост;
    // после фатального закрытия нужен полный вход с перезагрузкой
    tryResume = () => {
      if (fatalClosed) {
        return false
      }
      connection.connect()
      presence.start()
      catchUp()
      return true
    }

    // предупреждаем о несохранённых правках; очистка только при реальном
    // уходе со страницы (pagehide), чтобы отмена закрытия не ломала редактор
    window.addEventListener("beforeunload", (event) => {
      syncEditorText()
      flushCommit()
      if (connection.hasPendingUpdates() || hasStoredPending(user?.login) || hasDrafts(user?.login)) {
        event.preventDefault()
        event.returnValue = ""
      }
    })
    window.addEventListener("pagehide", (event) => {
      // соединение закрываем до сброса коммита: последняя пачка правок попадает
      // в очередь и сохраняется в localStorage, а не уходит в закрывающийся
      // сокет без подтверждения seq (иначе она потерялась бы при уходе со страницы)
      connection.close()
      syncEditorText()
      flushCommit()
      // одно сохранение неотправленной очереди для совместимости со старым
      // форматом; в горячем пути офлайн-правок очередь не сериализуется
      savePending(user?.login, roomId, connection.queuedUpdates())
      try {
        if (event && event.persisted) {
          localStorage.setItem(liveKey(tabId()), "1")
        } else {
          localStorage.removeItem(liveKey(tabId()))
        }
      } catch {
      }
      if (docDirty && gapFrom === null) {
        const snapshot = exportSnapshot()
        if (snapshot !== null) {
          saveSnapshot(roomId, lastSeq, snapshot, generation ?? undefined)
          docDirty = false
        }
      }
      if (!(event && event.persisted)) {
        editor.disposeLanguage()
        unsubscribeRemoteChanges()
        unsubscribeLocalUpdates()
        presence.stop()
      }
    })
  } catch (error) {
    console.error(error)
    const message = error === null || error === undefined ? "Неизвестная ошибка" : String(error.message || error)
    showError("Не удалось запустить редактор: " + message)
  }
}

window.addEventListener("pageshow", event => {
  if (!event.persisted) {
    return
  }
  if (tryResume !== null && tryResume()) {
    return
  }
  window.location.reload()
})

start()
