const STATUS_LABELS = {
  online: "online",
  connecting: "подключение…",
  polling: "fallback: polling",
  offline: "offline",
}

const statusEl = document.querySelector("[data-status]")
const roomEl = document.querySelector("[data-room-label]")
const usersEl = document.querySelector("[data-users]")
const joinEl = document.querySelector("[data-join]")
const joinFormEl = document.querySelector("[data-join-form]")
const joinNameEl = document.querySelector("[data-join-name]")
const errorEl = document.querySelector("[data-error]")

export const setStatus = (status) => {
  statusEl.dataset.status = status
  const label = STATUS_LABELS[status]
  if (label === undefined) {
    statusEl.textContent = status
  } else {
    statusEl.textContent = label
  }
}

export const setRoom = (roomId) => {
  roomEl.textContent = roomId
}

export const setUsers = (users) => {
  usersEl.textContent = ""
  for (const user of users) {
    const item = document.createElement("li")
    const dot = document.createElement("span")
    dot.className = "dot"
    dot.style.background = user.color
    const name = document.createElement("span")
    if (user.name !== undefined && user.name !== null && user.name !== "") {
      name.textContent = user.name
    } else {
      name.textContent = "Аноним"
    }
    item.appendChild(dot)
    item.appendChild(name)
    usersEl.appendChild(item)
  }
}

export const showError = (message) => {
  errorEl.textContent = message
  errorEl.hidden = false
}

export const hideError = () => {
  errorEl.hidden = true
}

export const hideJoin = () => {
  joinEl.hidden = true
}

// резолвит имя из формы входа и прячет оверлей
export const askJoinName = () => new Promise((resolve) => {
  const onSubmit = (event) => {
    event.preventDefault()
    const name = joinNameEl.value.trim()
    if (name === "") {
      return
    }
    joinFormEl.removeEventListener("submit", onSubmit)
    hideJoin()
    resolve(name)
  }
  joinFormEl.addEventListener("submit", onSubmit)
})
