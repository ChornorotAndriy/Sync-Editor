const draftPrefix = (login, roomId) => "sync_draft:" + (login || "anon") + ":" + roomId + ":"
const userPrefix = (login) => "sync_draft:" + (login || "anon") + ":"

const scanKeys = (prefix) => {
  const keys = []
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i)
      if (key !== null && key.startsWith(prefix)) {
        keys.push(key)
      }
    }
  } catch {
  }
  return keys
}

export const loadDrafts = (login, roomId) => {
  const drafts = []
  const seen = new Set()
  for (const key of scanKeys(draftPrefix(login, roomId))) {
    try {
      const record = JSON.parse(localStorage.getItem(key))
      if (
        record && typeof record.id === "string" && typeof record.update === "string" &&
        !seen.has(record.id)
      ) {
        seen.add(record.id)
        const draft = { id: record.id, update: record.update }
        if (typeof record.generation === "string" && record.generation.length > 0) {
          draft.generation = record.generation
        }
        drafts.push(draft)
      }
    } catch {
    }
  }
  return drafts
}

export const saveDraft = (login, roomId, id, update, generation) => {
  try {
    const record = { id, update }
    if (typeof generation === "string" && generation.length > 0) {
      record.generation = generation
    }
    localStorage.setItem(draftPrefix(login, roomId) + id, JSON.stringify(record))
  } catch {
  }
}

export const removeDraft = (login, roomId, id) => {
  try {
    localStorage.removeItem(draftPrefix(login, roomId) + id)
  } catch {
  }
}

export const removeDraftByUpdate = (login, roomId, update) => {
  for (const key of scanKeys(draftPrefix(login, roomId))) {
    try {
      const record = JSON.parse(localStorage.getItem(key))
      if (record && record.update === update) {
        localStorage.removeItem(key)
        return typeof record.id === "string" ? record.id : null
      }
    } catch {
    }
  }
  return null
}

export const hasDrafts = (login) => scanKeys(userPrefix(login)).length > 0
