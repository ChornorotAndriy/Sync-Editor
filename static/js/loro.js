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

export const onLocalUpdates = (doc, handler) => doc.subscribeLocalUpdates(handler)

export const onRemoteTextChanges = (doc, handler) =>
  doc.subscribe((batch) => {
    if (batch.by !== "import") {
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
