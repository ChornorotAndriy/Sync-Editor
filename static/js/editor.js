import { bindLanguage } from "./language.js"

// Инкрементальное ведение позиции вместо cm.posFromIndex на каждый элемент:
// posFromIndex линейно сканирует строки, здесь проход по строкам один на всю
// дельту — O(строк дельты), а не O(строк документа × элементов).
export const applyDelta = (cm, deltas) => {
  let line = cm.firstLine()
  let ch = 0
  const advance = (count) => {
    let remaining = count
    while (remaining > 0) {
      const text = cm.getLine(line)
      if (text === undefined || text === null) {
        break
      }
      const left = text.length - ch
      if (remaining <= left) {
        ch += remaining
        remaining = 0
      } else {
        remaining -= left + 1
        line += 1
        ch = 0
      }
    }
  }
  for (const item of deltas) {
    if (item.retain) {
      advance(item.retain)
      continue
    }
    if (item.delete) {
      const from = { line, ch }
      advance(item.delete)
      cm.replaceRange("", from, { line, ch }, "remote")
      continue
    }
    if (typeof item.insert === "string") {
      cm.replaceRange(item.insert, { line, ch }, null, "remote")
      const parts = item.insert.split("\n")
      if (parts.length === 1) {
        ch += parts[0].length
      } else {
        line += parts.length - 1
        ch = parts[parts.length - 1].length
      }
      continue
    }
  }
}

export const createEditor = (textarea, { doc, onLocalChange }) => {
  const cm = window.CodeMirror.fromTextArea(textarea, {
    mode: "text/plain",
    theme: "sync",
    lineNumbers: true,
    lineWrapping: true,
    readOnly: "nocursor",
  })

  const disposeLanguage = bindLanguage(cm, document.querySelector("[data-language]"), doc)
  let applyingRemote = false

  cm.on("changes", (instance, changes) => {
    if (applyingRemote) {
      return
    }
    const edits = []
    for (const change of changes) {
      if (change.origin === "remote") {
        continue
      }
      edits.push({
        offset: instance.indexFromPos(change.from),
        removedText: change.removed.join("\n"),
        insertedText: change.text.join("\n"),
      })
    }
    if (edits.length > 0) {
      onLocalChange(edits)
    }
  })

  const applyRemoteDelta = (deltas) => {
    applyingRemote = true
    try {
      cm.operation(() => applyDelta(cm, deltas))
    } finally {
      applyingRemote = false
    }
  }

  const setText = (value) => {
    applyingRemote = true
    cm.setValue(value)
    applyingRemote = false
  }

  const setReadOnly = (locked) => {
    if (locked) {
      cm.setOption("readOnly", "nocursor")
    } else {
      cm.setOption("readOnly", false)
    }
  }

  const focus = () => cm.focus()
  const getText = () => cm.getValue()

  return { applyRemoteDelta, setText, setReadOnly, focus, getText, disposeLanguage }
}
