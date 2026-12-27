const COLORS = ["#f472b6", "#34d399", "#60a5fa", "#fbbf24", "#f87171", "#a78bfa", "#38bdf8", "#4ade80"]

export const randomClientId = () => {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID()
  }
  return "client-" + Date.now() + "-" + Math.floor(Math.random() * 1e9)
}

export const randomColor = () => COLORS[Math.floor(Math.random() * COLORS.length)]

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export const readPreference = (key) => {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export const savePreference = (key, value) => {
  try {
    if (value) {
      localStorage.setItem(key, value)
    } else {
      localStorage.removeItem(key)
    }
  } catch {
    return
  }
}

export const parseRoomId = () => {
  const match = window.location.pathname.match(/^\/room\/([^/?#]+)/)
  if (match === null) {
    return null
  }
  return decodeURIComponent(match[1])
}

const BASE64_CHUNK = 0x8000

export const toBase64 = (bytes) => {
  let binary = ""
  for (let i = 0; i < bytes.length; i += BASE64_CHUNK) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + BASE64_CHUNK))
  }
  return window.btoa(binary)
}

export const fromBase64 = (text) => {
  // нативный проход Uint8Array.from вместо явного JS-цикла по каждому байту:
  // заметно быстрее на большой истории, результат идентичен
  return Uint8Array.from(window.atob(text), (char) => char.charCodeAt(0))
}
