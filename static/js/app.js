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
import { parseRoomId, fromBase64, toBase64 } from "./utils.js"

const wsUrl = (roomId) => {
  const protocol = window.location.protocol === "https:" ? "wss://" : "ws://"
  return protocol + window.location.host + "/ws/" + encodeURIComponent(roomId)
}

const start = async () => {
  try {
    const [user] = await Promise.all([getGitHubUser().catch(() => null), initLoro()])
    let roomId = parseRoomId() ?? lastRoom(user?.login)
    if (roomId === null) {
      roomId = (await createRoom()).roomId
    }
    window.history.replaceState(null, "", "/room/" + encodeURIComponent(roomId))
    setRoom(roomId)
    hideError()

    const { doc, text } = createDoc(null)

    const name = takeSwitch(user?.login, roomId) ?? await askJoinName(user?.login)

    const editorEl = document.querySelector("[data-editor]")
    const editorWrapEl = document.querySelector(".editor-wrap")

    let lastSeq = 0
    const applyIncoming = (entry) => {
      const imported = applyUpdate(doc, fromBase64(entry.update))
      if (!imported) {
        return
      }
      if (entry.seq > lastSeq) {
        lastSeq = entry.seq
      }
    }

    let after = 0
    while (true) {
      const history = await getHistory(roomId, after)
      if (history.updates.length === 0) {
        break
      }
      for (const entry of history.updates) {
        applyIncoming(entry)
      }
      after = history.updates[history.updates.length - 1].seq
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
        commit(doc)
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
      buildHello: () => ({
        type: "hello",
        roomId,
        clientId: presence.clientId,
        user: presence.user,
        lastSeq,
      }),
      onHistory: (updates) => {
        for (const entry of updates) {
          applyIncoming(entry)
        }
      },
      onUpdate: (message) => {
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
      onFatal: showError,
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

    bindRooms({
      login: user?.login,
      roomId,
      name,
      hasPendingUpdates: connection.hasPendingUpdates,
      onError: showError,
    })

    const github = createGitHubActions({
      roomId,
      getText: () => text.toString(),
      hasPendingUpdates: connection.hasPendingUpdates,
      onError: showError,
    })
    github.refresh(user)

    const unsubscribeLocalUpdates = onLocalUpdates(doc, (bytes) => {
      connection.sendUpdate(presence.clientId, toBase64(bytes))
    })

    connection.connect()
    presence.start()
    editor.setReadOnly(false)
    editor.focus()

    window.addEventListener("beforeunload", () => {
      editor.disposeLanguage()
      unsubscribeRemoteChanges()
      unsubscribeLocalUpdates()
      presence.stop()
      connection.close()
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
