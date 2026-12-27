import init, { LoroDoc } from "../vendor/loro/index.js"

let wasmReady = null

export const initLoro = () => {
  if (wasmReady === null) {
    wasmReady = init()
  }
  return wasmReady
}

export const createDoc = (peerId) => {
  const doc = new LoroDoc()
  if (peerId !== null && peerId !== undefined) {
    doc.setPeerId(peerId)
  }
  const text = doc.getText("text")
  return { doc, text }
}

export const applyUpdate = (doc, bytes) => {
  if (!bytes || bytes.length === 0) {
    return false
  }
  try {
    doc.import(bytes)
    return true
  } catch (error) {
    console.error("Loro import failed", error)
    return false
  }
}

export const applyUpdates = (doc, updates, requireAll = false) => {
  if (!Array.isArray(updates)) {
    return false
  }
  const batch = []
  for (const bytes of updates) {
    if (bytes && bytes.length > 0) {
      batch.push(bytes)
    }
  }
  if (batch.length === 0 || (requireAll && batch.length !== updates.length)) {
    return false
  }
  if (typeof doc.importBatch === "function") {
    try {
      doc.importBatch(batch)
      return true
    } catch (error) {
      console.error("Loro batch import failed", error)
    }
  }
  let applied = false
  for (const bytes of batch) {
    if (applyUpdate(doc, bytes)) {
      applied = true
    } else if (requireAll) {
      return false
    }
  }
  return applied
}

export const onLocalUpdates = (doc, handler) => doc.subscribeLocalUpdates(handler)

export const onRemoteTextChanges = (doc, handler) =>
  doc.subscribe((batch) => {
    if (batch.by !== "import" && batch.by !== "checkout") {
      return
    }
    for (const event of batch.events) {
      if (event.diff && event.diff.type === "text") {
        try {
          handler(event.diff.diff)
        } catch (error) {
          console.error("Could not apply remote text delta", error)
        }
      }
    }
  })

export const commit = (doc) => {
  doc.commit()
}
