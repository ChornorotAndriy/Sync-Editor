export const createEditor = (textarea, { onLocalChange }) => {
  const cm = window.CodeMirror.fromTextArea(textarea, {
    lineWrapping: true,
    readOnly: "nocursor",
  })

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
      cm.operation(() => {
        let offset = 0
        for (const item of deltas) {
          if (item.retain) {
            offset += item.retain
            continue
          }
          if (item.delete) {
            cm.replaceRange("", cm.posFromIndex(offset), cm.posFromIndex(offset + item.delete), "remote")
            continue
          }
          if (typeof item.insert === "string") {
            cm.replaceRange(item.insert, cm.posFromIndex(offset), null, "remote")
            offset += item.insert.length
            continue
          }
        }
      })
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

  return { applyRemoteDelta, setText, setReadOnly, focus, getText }
}
