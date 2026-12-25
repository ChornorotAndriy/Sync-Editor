import { exportGist, getGitHubUser, getRoomGist } from "./api.js"

const loginEl = document.querySelector("[data-github-login]")
const saveEl = document.querySelector("[data-github-save]")
const linkEl = document.querySelector("[data-github-link]")

const showLink = (gist) => {
  if (gist === null || gist === undefined) {
    linkEl.hidden = true
    return
  }
  linkEl.href = gist.url
  linkEl.hidden = false
}

export const createGitHubExport = ({ roomId, getText, onError }) => {
  loginEl.href = "/api/github/login?room=" + encodeURIComponent(roomId)

  const refresh = async () => {
    try {
      await getGitHubUser()
    } catch (error) {
      loginEl.hidden = false
      saveEl.hidden = true
      return
    }
    loginEl.hidden = true
    saveEl.hidden = false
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

  return { refresh }
}
