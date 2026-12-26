import { createRoom } from "./api.js"
import { readPreference, savePreference } from "./utils.js"

const validId = value => typeof value === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(value)
const roomsKey = login => "sync_rooms:" + login
const lastKey = login => "sync_last_room:" + login
const SWITCH_KEY = "sync_room_switch"

export const listRooms = (login) => {
  if (!login) return []
  try {
    const ids = JSON.parse(readPreference(roomsKey(login)))
    return Array.isArray(ids) ? [...new Set(ids.filter(validId))] : []
  } catch {
    return []
  }
}

export const lastRoom = (login) => {
  if (!login) return null
  const id = readPreference(lastKey(login)) ?? readPreference("sync_last_room")
  return validId(id) ? id : null
}

const addRoom = (login, roomId) => {
  if (!login || !validId(roomId)) return
  const rooms = listRooms(login)
  if (!rooms.includes(roomId)) {
    rooms.push(roomId)
    savePreference(roomsKey(login), JSON.stringify(rooms))
  }
}

export const rememberRoom = (login, roomId) => {
  if (!login || !validId(roomId)) return
  addRoom(login, roomId)
  savePreference(lastKey(login), roomId)
  if (readPreference("sync_last_room") !== null) savePreference("sync_last_room", null)
}

export const switchRoom = (login, roomId, name) => {
  if (!validId(roomId)) return
  try {
    sessionStorage.setItem(SWITCH_KEY, JSON.stringify({ login, roomId, name }))
  } catch {
  }
  window.location.assign("/room/" + encodeURIComponent(roomId))
}

export const takeSwitch = (login, roomId) => {
  try {
    const saved = sessionStorage.getItem(SWITCH_KEY)
    sessionStorage.removeItem(SWITCH_KEY)
    const next = JSON.parse(saved)
    if (login && next?.login === login && next.roomId === roomId && typeof next.name === "string") {
      return next.name.slice(0, 32)
    }
  } catch {
  }
  return null
}

export const bindRooms = ({ login, roomId, name, hasPendingUpdates, onError }) => {
  const select = document.querySelector("[data-room-select]")
  const create = document.querySelector("[data-room-create]")
  const render = () => {
    const rooms = listRooms(login)
    if (!rooms.includes(roomId)) rooms.push(roomId)
    select.textContent = ""
    rooms.forEach((id, index) => {
      const option = document.createElement("option")
      option.value = id
      option.title = id
      option.textContent = /^[a-f0-9]{32}$/.test(id) ? "Комната " + (index + 1) + " · " + id.slice(0, 6) : id
      select.appendChild(option)
    })
    select.value = roomId
    select.title = "Переключить комнату · " + roomId
  }

  const canLeave = () => {
    if (!hasPendingUpdates()) return true
    onError("Есть неотправленные правки. Дождитесь синхронизации и повторите попытку.")
    return false
  }

  select.addEventListener("change", () => {
    const id = select.value
    select.value = roomId
    if (id !== roomId && canLeave()) switchRoom(login, id, name)
  })

  create.addEventListener("click", async () => {
    if (create.disabled || !canLeave()) return
    create.disabled = select.disabled = true
    try {
      const room = await createRoom()
      if (canLeave()) {
        switchRoom(login, room.roomId, name)
        return
      }
      addRoom(login, room.roomId)
      render()
    } catch (error) {
      onError(error instanceof TypeError
        ? "Не удалось связаться с сервером. Попробуйте ещё раз."
        : "Не удалось создать комнату: " + error.message)
    }
    create.disabled = select.disabled = false
  })

  rememberRoom(login, roomId)
  render()
  window.addEventListener("storage", event => {
    if (event.key === roomsKey(login) || event.key === null) render()
  })
}
