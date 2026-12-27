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

  let anchorValid = false
  let anchorLine = 0
  let anchorCh = 0
  let anchorIndex = 0

  const offsetOf = (pos) => {
    if (anchorValid) {
      let line = anchorLine
      let index = anchorIndex - anchorCh
      let intact = true
      while (line < pos.line) {
        const text = cm.getLine(line)
        if (text === undefined || text === null) {
          intact = false
          break
        }
        index += text.length + 1
        line += 1
      }
      while (intact && line > pos.line) {
        line -= 1
        const text = cm.getLine(line)
        if (text === undefined || text === null) {
          intact = false
          break
        }
        index -= text.length + 1
      }
      if (intact) {
        return index + pos.ch
      }
    }
    return cm.indexFromPos(pos)
  }

  cm.on("beforeChange", (instance, change) => {
    if (applyingRemote || change.origin === "remote") {
      anchorValid = false
      return
    }
    const offset = offsetOf(change.from)
    const removedText = instance.getRange(change.from, change.to)
    const insertedText = change.text.join("\n")
    if (change.text.length === 1) {
      anchorLine = change.from.line
      anchorCh = change.from.ch + change.text[0].length
    } else {
      anchorLine = change.from.line + change.text.length - 1
      anchorCh = change.text[change.text.length - 1].length
    }
    anchorIndex = offset + insertedText.length
    anchorValid = true
    if (removedText.length > 0 || insertedText.length > 0) {
      onLocalChange([{ offset, removedText, insertedText }])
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
