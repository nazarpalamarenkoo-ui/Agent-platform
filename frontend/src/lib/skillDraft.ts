import { getErrorMessage, isApiError } from "@/lib/http"
import type { HintResponse, SkillDraftResult } from "@/types/Index"

export function pollDelay(updateCount: number): number {
  return Math.min(3000, 2000 + updateCount * 250)
}

export function draftErrorMessage(error: unknown): string {
  if (isApiError(error)) {
    if (error.status === 429) {
      return `Too many requests.${error.retryAfter ? ` Try again in ${error.retryAfter}s.` : " Try again in a moment."}`
    }
    if (error.status === 409) {
      return "Can't create this skill: you've reached the limit of 50 custom skills, or a skill with this name already exists."
    }
    if (error.status === 503) {
      return "The generation queue is temporarily unavailable. Try again in a minute."
    }
    if (error.status === 0) {
      return "Can't reach the server."
    }
  }
  return getErrorMessage(error)
}

const STORAGE_KEY = "skillDraft.jobId"
const INLINE_KEY = "skillDraft.inline"
const EDITS_KEY = "skillDraft.edits"
const HINT_KEY = "skillDraft.hint"

export interface StoredDraftEdits {
  jobId: number
  name: string
  description: string
  content: string
}

export interface StoredHintState {
  intent: string
  data: HintResponse
}

export function readStoredJob(): number | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY)
    const id = raw === null ? NaN : Number(raw)
    return Number.isInteger(id) && id > 0 ? id : null
  } catch {
    return null
  }
}

export function storeJob(id: number): void {
  try {
    sessionStorage.setItem(STORAGE_KEY, String(id))
  } catch {
  }
}

export function clearStoredJob(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY)
  } catch {
  }
}

export function readStoredInlineDraft(): SkillDraftResult | null {
  try {
    const raw = sessionStorage.getItem(INLINE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as SkillDraftResult
    return parsed && typeof parsed.content === "string" ? parsed : null
  } catch {
    return null
  }
}

export function storeInlineDraft(draft: SkillDraftResult): void {
  try {
    sessionStorage.setItem(INLINE_KEY, JSON.stringify(draft))
  } catch {
  }
}

export function clearStoredInlineDraft(): void {
  try {
    sessionStorage.removeItem(INLINE_KEY)
  } catch {
  }
}

export function readStoredDraftEdits(jobId: number): StoredDraftEdits | null {
  try {
    const raw = sessionStorage.getItem(EDITS_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as StoredDraftEdits
    return parsed && parsed.jobId === jobId ? parsed : null
  } catch {
    return null
  }
}

export function storeDraftEdits(edits: StoredDraftEdits): void {
  try {
    sessionStorage.setItem(EDITS_KEY, JSON.stringify(edits))
  } catch {
  }
}

export function clearStoredDraftEdits(): void {
  try {
    sessionStorage.removeItem(EDITS_KEY)
  } catch {
  }
}

export function readStoredHint(): StoredHintState | null {
  try {
    const raw = sessionStorage.getItem(HINT_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as StoredHintState
    return parsed && parsed.data && typeof parsed.intent === "string" ? parsed : null
  } catch {
    return null
  }
}

export function storeHint(state: StoredHintState): void {
  try {
    sessionStorage.setItem(HINT_KEY, JSON.stringify(state))
  } catch {
  }
}

export function clearStoredHint(): void {
  try {
    sessionStorage.removeItem(HINT_KEY)
  } catch {
  }
}

export function clearAllDraftStorage(): void {
  clearStoredJob()
  clearStoredInlineDraft()
  clearStoredDraftEdits()
  clearStoredHint()
}
