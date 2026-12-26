import { exportGist, getRoomGist, logoutGitHub } from "./api.js"
import { openGistImport } from "./gist-import.js"

const loginEl = document.querySelector("[data-github-login]")
const importEl = document.querySelector("[data-github-import]")
const saveEl = document.querySelector("[data-github-save]")
const linkEl = document.querySelector("[data-github-link]")
const logoutEl = document.querySelector("[data-github-logout]")

const showLink = (gist) => {
  if (gist === null || gist === undefined) {
    linkEl.hidden = true
    return
  }
  linkEl.href = gist.url
  linkEl.hidden = false
}

export const createGitHubActions = ({ roomId, getText, hasPendingUpdates, onError }) => {
  loginEl.href = "/api/github/login?room=" + encodeURIComponent(roomId)
  importEl.addEventListener("click", () => openGistImport(hasPendingUpdates))

  const refresh = async (user) => {
    importEl.hidden = !user
    if (!user) {
      loginEl.hidden = false
      saveEl.hidden = true
      logoutEl.hidden = true
      showLink(null)
      return
    }
    loginEl.hidden = true
    saveEl.hidden = false
    logoutEl.hidden = false
    const { gist } = await getRoomGist(roomId)
    showLink(gist)
  }

  saveEl.addEventListener("click", async () => {
    saveEl.disabled = true
    try {
      const { gist } = await exportGist(roomId, getText(), `${roomId}.md`)
      showLink(gist)
    } catch (error) {
      onError("Не удалось сохранить в Gist: " + String(error.message || error))
    } finally {
      saveEl.disabled = false
    }
  })

  logoutEl.addEventListener("click", async () => {
    logoutEl.disabled = true
    try {
      await logoutGitHub()
    } catch (error) {
      onError("Не удалось выйти: " + String(error.message || error))
    } finally {
      logoutEl.disabled = false
    }
    await refresh(null)
  })

  return { refresh }
}
