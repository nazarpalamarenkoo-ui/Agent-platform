import type { ReactNode } from "react"
import { Notice } from "@/components/Notice"
import { Button } from "@/components/ui/button"
import { getErrorMessage } from "@/lib/http"
import { cn } from "@/lib/utils"
import type { AgentRead } from "@/types/Index"

interface AgentPickerProps {
  agents: AgentRead[]
  selectedIds: number[]
  onToggle: (id: number) => void
  onDelete?: (agent: AgentRead) => void
  canDelete?: (agent: AgentRead) => boolean
  deleting?: boolean
  deleteError?: Error | null
  locked?: boolean
  loading: boolean
  error: Error | null
  action?: ReactNode
}

export function AgentPicker({
  agents,
  selectedIds,
  onToggle,
  onDelete,
  canDelete,
  deleting = false,
  deleteError = null,
  locked = false,
  loading,
  error,
  action,
}: AgentPickerProps) {
  return (
    <section>
      <div className="mb-3 flex items-center justify-between gap-4">
        <div>
          <h2 className="font-serif text-2xl">
            Agent profiles{" "}
            <span className="font-mono text-xs text-muted-foreground">
              {selectedIds.length}/{agents.length}
            </span>
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">
            Select one or multiple agent profiles to form a multi-agent team bundle.
          </p>
        </div>
        {action}
      </div>

      {deleteError ? (
        <div className="mb-3">
          <Notice tone="error">{getErrorMessage(deleteError)}</Notice>
        </div>
      ) : null}

      {loading ? (
        <p className="font-mono text-xs text-muted-foreground">Loading…</p>
      ) : error ? (
        <Notice tone="error">{getErrorMessage(error)}</Notice>
      ) : agents.length === 0 ? (
        <p className="text-sm text-muted-foreground">No agent profiles yet.</p>
      ) : (
        <div role="group" aria-label="Agent profiles" className="grid gap-3 sm:grid-cols-2">
          {agents.map((agent) => {
            const active = selectedIds.includes(agent.id)
            const orderIdx = selectedIds.indexOf(agent.id)
            const deletable = Boolean(onDelete && canDelete?.(agent))
            const disabled = locked && !active

            return (
              <div
                key={agent.id}
                className={cn(
                  "flex flex-col justify-between rounded-lg border p-4 transition-colors",
                  active ? "border-red bg-accent" : "border-hairline/30 hover:bg-accent/60",
                  disabled ? "opacity-40" : "",
                )}
              >
                <button
                  type="button"
                  aria-pressed={active}
                  disabled={disabled}
                  onClick={() => onToggle(agent.id)}
                  className="w-full text-left focus-visible:outline-none"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{agent.agent_name}</span>
                      {agent.owner_id != null ? (
                        <span className="rounded border border-hairline/30 px-1.5 font-mono text-[10px] text-muted-foreground">
                          private
                        </span>
                      ) : null}
                    </span>
                    {active ? (
                      <span className="rounded border border-red/50 px-1.5 py-0.5 font-mono text-[10px] uppercase text-red-deep">
                        #{orderIdx + 1} selected
                      </span>
                    ) : null}
                  </div>
                  <p className="mt-1 text-sm text-muted-foreground">{agent.description}</p>
                </button>

                <div className="mt-2 flex items-center justify-between gap-2">
                  <p className="font-mono text-xs text-muted-foreground">
                    {agent.skills.length} skills · {agent.tools.length} tools
                  </p>
                  {deletable ? (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={deleting}
                      aria-label={`Delete profile: ${agent.agent_name}`}
                      onClick={() => onDelete?.(agent)}
                      className="h-7 px-2 text-xs text-muted-foreground hover:text-destructive"
                    >
                      Delete
                    </Button>
                  ) : null}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
