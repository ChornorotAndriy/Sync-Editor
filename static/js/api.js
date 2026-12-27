const BASE = "/api"

class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.name = "ApiError"
    this.status = status
  }
}

const request = async (method, path, body, signal) => {
  const options = { method, headers: {}, signal }
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json"
    options.body = JSON.stringify(body)
  }
  const response = await fetch(BASE + path, options)
  if (!response.ok) {
    let message = `HTTP ${response.status} для ${method} ${path}`
    try {
      const data = await response.json()
      if (data && typeof data.detail === "string") {
        message = data.detail
      }
    } catch (error) {
    }
    throw new ApiError(response.status, message)
  }
  return response.json()
}

export const checkHealth = () => request("GET", "/health")

export const createRoom = (roomId, initialUpdates) =>
  request("POST", "/rooms", { roomId, initialUpdates })

export const getRoom = (roomId) => request("GET", `/rooms/${roomId}`)

// limit идёт первым параметром: URL без limit остаётся байт-в-байт прежним,
// а с limit заканчивается на after=<seq> (совместимо с существующими проверками)
export const getHistory = (roomId, after, limit) =>
  request("GET", `/rooms/${roomId}/history?` + (limit ? `limit=${limit}&after=${after}` : `after=${after}`))

// доверенный серверный снимок для первого входа; старый сервер вернёт 404,
// вызывающий молча откатится к полной истории (getHistory)
export const getSnapshot = (roomId) => request("GET", `/rooms/${roomId}/snapshot`)

export const getPresence = (roomId) => request("GET", `/rooms/${roomId}/presence`)

export const postPresence = (roomId, clientId, user) =>
  request("POST", `/rooms/${roomId}/presence`, { clientId, user })

export const pollUpdates = (roomId, after, timeout, signal) =>
  request("GET", `/rooms/${roomId}/poll?after=${after}&timeout=${timeout}`, undefined, signal)

export const getGitHubUser = () => request("GET", "/github/me")

export const logoutGitHub = () => request("POST", "/github/logout")

export const getGistFiles = (url, signal) =>
  request("POST", "/github/gist/files", { url }, signal)

export const getRoomGist = (roomId) => request("GET", `/rooms/${roomId}/gist`)

export const exportGist = (roomId, content, filename) =>
  request("POST", `/rooms/${roomId}/gist`, { content, filename })
