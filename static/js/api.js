const BASE = "/api"

class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.name = "ApiError"
    this.status = status
  }
}

const request = async (method, path, body) => {
  const options = { method, headers: {} }
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json"
    options.body = JSON.stringify(body)
  }
  const response = await fetch(BASE + path, options)
  if (!response.ok) {
    throw new ApiError(response.status, `HTTP ${response.status} для ${method} ${path}`)
  }
  return response.json()
}

export const checkHealth = () => request("GET", "/health")

export const createRoom = (roomId) => {
  if (roomId) {
    return request("POST", "/rooms", { roomId })
  }
  return request("POST", "/rooms", {})
}

export const getRoom = (roomId) => request("GET", `/rooms/${roomId}`)

export const getHistory = (roomId, after) => request("GET", `/rooms/${roomId}/history?after=${after}`)

export const getPresence = (roomId) => request("GET", `/rooms/${roomId}/presence`)

export const postPresence = (roomId, clientId, user) =>
  request("POST", `/rooms/${roomId}/presence`, { clientId, user })

export const pollUpdates = (roomId, after, timeout) =>
  request("GET", `/rooms/${roomId}/poll?after=${after}&timeout=${timeout}`)

export const getGitHubUser = () => request("GET", "/github/me")

export const logoutGitHub = () => request("POST", "/github/logout")

export const getRoomGist = (roomId) => request("GET", `/rooms/${roomId}/gist`)

export const exportGist = (roomId, content, filename) =>
  request("POST", `/rooms/${roomId}/gist`, { content, filename })
