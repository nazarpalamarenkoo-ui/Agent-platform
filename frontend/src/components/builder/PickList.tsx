import type { ReactNode } from "react"
import { Notice } from "@/components/Notice"
import { getErrorMessage } from "@/lib/http"

export interface PickItem {
  id: number
  title: string
  description: string
  badges?: string[]
}

interface PickListProps {
  title: string
  items: PickItem[]
  selected: number[]
  onToggle: (id: number) => void
  loading: boolean
  error: Error | null
  emptyText: string
  action?: ReactNode
}

export function PickList({
  title,
  items,
  selected,
  onToggle,
  loading,
  error,
  emptyText,
  action,
}: PickListProps) {
  return (
    <section>
      <div className="mb-3 flex items-center justify-between gap-4">
        <h2 className="font-serif text-2xl">
          {title}{" "}
          <span className="font-mono text-xs text-muted-foreground">
            {selected.length}/{items.length}
          </span>
        </h2>
        {action}
      </div>

      {loading ? (
        <p className="font-mono text-xs text-muted-foreground">Loading…</p>
      ) : error ? (
        <Notice tone="error">{getErrorMessage(error)}</Notice>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{emptyText}</p>
      ) : (
        <ul className="max-h-80 divide-y divide-hairline/15 overflow-y-auto border-y border-hairline/15 pr-3">
          {items.map((item) => (
            <li key={item.id}>
              <label className="group flex cursor-pointer items-start gap-3 py-3 transition-colors hover:bg-secondary/40">
                <input
                  type="checkbox"
                  checked={selected.includes(item.id)}
                  onChange={() => onToggle(item.id)}
                  className="peer sr-only"
                />
                <span
                  aria-hidden="true"
                  className="mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-[3px] border border-hairline/40 bg-card text-transparent transition-colors group-hover:border-hairline/70 peer-checked:border-primary peer-checked:bg-primary peer-checked:text-primary-foreground peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-1"
                >
                  <svg viewBox="0 0 12 10" className="size-2.5 fill-none stroke-current stroke-[2]">
                    <polyline points="1.5 5.5 4.5 8.5 10.5 1.5" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-medium leading-snug">{item.title}</span>
                    {item.badges?.map((badge) => (
                      <span
                        key={badge}
                        className="rounded border border-hairline/30 px-1.5 font-mono text-[10px] text-muted-foreground"
                      >
                        {badge}
                      </span>
                    ))}
                  </span>
                  <span className="mt-0.5 block break-words text-sm leading-relaxed text-muted-foreground">
                    {item.description}
                  </span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}