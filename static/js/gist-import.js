import { createRoom, getGistFiles } from "./api.js"
import { languageForFile } from "./language.js"
import { commit, createDoc, onLocalUpdates } from "./loro.js"
import { toBase64 } from "./utils.js"

export const gistUpdates = (file) => {
  const { doc, text } = createDoc(null)
  const updates = []
  const unsubscribe = onLocalUpdates(doc, bytes => updates.push(toBase64(bytes)))
  doc.getMap("settings").set("language", languageForFile(file))
  const content = file.content.replace(/\r\n?/g, "\n")
  for (const part of content.match(/[\s\S]{1,60000}/gu) ?? [""]) {
    text.insert(text.length, part)
    commit(doc)
  }
  unsubscribe()
  return updates
}

export const openGistImport = (hasPendingUpdates) => {
  const dialog = document.querySelector(".gist-dialog")
  const form = dialog.querySelector("form")
  const url = form.querySelector("#gist-url")
  const picker = form.querySelector("[data-gist-files]")
  const select = form.querySelector("#gist-file")
  const note = form.querySelector("[data-gist-note]")
  const error = form.querySelector("[role=alert]")
  const cancel = form.querySelector("[type=button]")
  const submit = form.querySelector("[type=submit]")
  const controller = new AbortController()
  let files = null

  const setBusy = (busy) => {
    submit.disabled = busy
    cancel.disabled = busy && files !== null
    url.readOnly = busy
    select.disabled = busy
    if (busy) {
      submit.textContent = files ? "Создаём комнату…" : "Загружаем…"
    } else {
      submit.textContent = files ? "Создать комнату" : "Показать файлы"
    }
  }

  const resetFiles = () => {
    files = null
    select.replaceChildren()
    picker.hidden = true
    error.hidden = true
    setBusy(false)
  }

  const showFiles = (result) => {
    files = result.files
    for (const file of files) {
      const option = new Option(file.filename)
      if (file.content === null) {
        option.disabled = true
        option.textContent += " (недоступен)"
      }
      select.add(option)
    }
    select.selectedIndex = files.findIndex(file => file.content !== null)
    note.textContent = result.truncated ? "GitHub вернул только часть списка файлов." : ""
    if (files.some(file => file.content === null)) {
      note.textContent += " Для импорта доступны полные текстовые файлы до 1 МиБ."
    }
    note.hidden = !note.textContent
    picker.hidden = false
  }

  url.oninput = resetFiles
  cancel.onclick = () => dialog.close()
  dialog.oncancel = (event) => {
    if (cancel.disabled) event.preventDefault()
  }
  dialog.onclose = () => {
    controller.abort()
    form.reset()
    resetFiles()
  }
  form.onsubmit = async (event) => {
    event.preventDefault()
    if (submit.disabled) return
    error.hidden = true
    setBusy(true)
    try {
      if (!files) {
        const result = await getGistFiles(url.value.trim(), controller.signal)
        if (controller.signal.aborted) return
        showFiles(result)
      } else {
        if (hasPendingUpdates()) {
          throw new Error("В текущей комнате есть неотправленные правки. Дождитесь синхронизации и повторите попытку.")
        }
        const file = files[select.selectedIndex]
        const room = await createRoom(undefined, gistUpdates(file))
        window.location.assign("/room/" + encodeURIComponent(room.roomId))
        return
      }
    } catch (err) {
      if (controller.signal.aborted) return
      error.textContent = err instanceof TypeError ? "Не удалось связаться с сервером. Попробуйте ещё раз." : err.message
      error.hidden = false
    }
    setBusy(false)
    if (files) select.focus()
    else url.focus()
  }

  dialog.showModal()
}
