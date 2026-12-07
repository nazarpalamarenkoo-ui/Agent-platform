import { useState, type FormEvent } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useAuth } from "@/auth/useAuth"
import { domainsApi, knowledgeApi, knowledgePacksApi } from "@/api"
import { Chip } from "@/components/Chip"
import { Notice } from "@/components/Notice"
import { Button } from "@/components/ui/button"
import { ToolFields } from "@/components/builder/CreateForms"
import { SkillDraftCard } from "@/components/builder/SkillDraftCard"
import { useCatalogHint } from "@/hooks/useBundleBuilder"
import { useSkillDraft } from "@/hooks/useSkillDraft"
import { getErrorMessage, isApiError } from "@/lib/http"
import { readStoredHint, storeHint } from "@/lib/skillDraft"
import type { DomainRead, HintGap, HintResponse, KnowledgePackRead, MySkillRead } from "@/types/Index"

interface HintPanelProps {
  onApply: (hint: HintResponse) => void
  onSkillSaved: (skill: MySkillRead) => void
  onToolSaved?: (toolId: number) => void
  configBundleId?: number | null
}

const areaClass =
  "mt-2 w-full rounded-md border border-hairline/30 bg-transparent p-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"

function flattenDomains(domains: DomainRead[]): DomainRead[] {
  const result: DomainRead[] = []
  const visit = (items: DomainRead[]) => {
    for (const item of items) {
      result.push(item)
      visit(item.children ?? [])
    }
  }
  visit(domains)
  return Array.from(new Map(result.map((domain) => [domain.id, domain])).values())
}

function packSlug(name: string): string {
  return name
    .normalize("NFKD")
    .toLowerCase()
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^\p{L}\p{N}]+/gu, "-")
    .replace(/^-|-$/g, "")
}

function AdminPackGap({ gap }: { gap: HintGap }) {
  const [open, setOpen] = useState(false)
  const [domainId, setDomainId] = useState("")
  const [createdPack, setCreatedPack] = useState<KnowledgePackRead | null>(null)
  const [discoveryJobId, setDiscoveryJobId] = useState<number | null>(null)
  const queryClient = useQueryClient()
  const domains = useQuery({
    queryKey: ["domains", "for-knowledge-pack"],
    queryFn: ({ signal }) => domainsApi.list({ limit: 500 }, { signal }),
    enabled: open,
  })
  const createPack = useMutation({
    mutationFn: ({ selectedDomainId }: { selectedDomainId: number }) =>
      knowledgePacksApi.create({
        name: gap.name,
        description: gap.description,
        domain_id: selectedDomainId,
        slug: packSlug(gap.name),
      }),
    onSuccess: (pack) => {
      setCreatedPack(pack)
      void queryClient.invalidateQueries({ queryKey: ["catalog", "packs"] })
    },
  })
  const queueDiscovery = useMutation({
    mutationFn: () => {
      if (!createdPack) throw new Error("Create the knowledge pack first")
      return knowledgeApi.ingestWeb({
        query: `${gap.name}. ${gap.description}`,
        document_type: "manual",
        knowledge_type: "reference",
        knowledge_pack_id: createdPack.id,
      })
    },
    onSuccess: (job) => {
      setDiscoveryJobId(job.job_id)
    },
  })
  const discoveryJob = useQuery({
    queryKey: ["knowledge", "ingest-job", discoveryJobId],
    queryFn: ({ signal }) => knowledgeApi.job(discoveryJobId!, { signal }),
    enabled: discoveryJobId !== null,
    refetchInterval: (query) =>
      query.state.data?.status === "pending" || query.state.data?.status === "running"
        ? 2_000
        : false,
  })

  const busy = createPack.isPending || queueDiscovery.isPending
  const jobStatus = discoveryJob.data?.status
  const jobActive =
    discoveryJobId !== null &&
    (jobStatus === undefined || jobStatus === "pending" || jobStatus === "running")
  const jobDone = jobStatus === "done"
  const jobFailed = jobStatus === "failed"
  const domainOptions = domains.data ? flattenDomains(domains.data) : []
  return (
    <div className="mt-2">
      {createdPack && discoveryJobId === null ? (
        <p role="status" className="mb-2 text-xs text-muted-foreground">
          Created “{createdPack.name}”. Queue discovery to find and index documentation.
        </p>
      ) : null}
      <Button variant="outline" size="sm" disabled={busy} onClick={() => setOpen((value) => !value)}>
        {open ? "Cancel" : createdPack ? "Continue RAG indexing" : "Create pack and index"}
      </Button>
      {open ? (
        <div className="mt-3 space-y-3 rounded-lg border border-hairline/30 p-4">
          <p className="text-xs text-muted-foreground">
            Creates this pack, then searches for documentation and queues accepted sources for RAG ingestion.
          </p>
          {!createdPack ? (
            <label className="block text-sm">
              Knowledge domain
              <select
                aria-label={`Knowledge domain for ${gap.name}`}
                value={domainId}
                onChange={(event) => setDomainId(event.target.value)}
                className={areaClass}
              >
                <option value="">Select a domain</option>
                {domainOptions.map((domain) => (
                  <option key={domain.id} value={domain.id}>{domain.name}</option>
                ))}
              </select>
            </label>
          ) : (
            <p className="text-sm">Knowledge pack: <strong>{createdPack.name}</strong></p>
          )}
          {domains.isLoading ? (
            <p className="text-xs text-muted-foreground">Loading domains…</p>
          ) : null}
          {domains.error ? <Notice tone="error">{getErrorMessage(domains.error)}</Notice> : null}
          {createPack.error ? <Notice tone="error">{getErrorMessage(createPack.error)}</Notice> : null}
          {queueDiscovery.error ? (
            <Notice tone="error">
              Pack created, but discovery could not be queued: {getErrorMessage(queueDiscovery.error)}
            </Notice>
          ) : null}
          {discoveryJob.isError ? (
            <Notice tone="error">Could not load discovery job status: {getErrorMessage(discoveryJob.error)}</Notice>
          ) : null}
          {discoveryJob.data?.status === "pending" || discoveryJob.data?.status === "running" ? (
            <p role="status" className="text-sm">
              RAG discovery is {discoveryJob.data.status} (job #{discoveryJob.data.id})…
            </p>
          ) : null}
          {jobDone ? (() => {
            const result = discoveryJob.data?.result ?? {}
            const indexed = Array.isArray(result.succeeded) ? result.succeeded.length : 0
            const duplicates = Array.isArray(result.skipped_duplicates) ? result.skipped_duplicates.length : 0
            const failed = Array.isArray(result.failed) ? result.failed.length : 0
            return (
              <p role="status" className="text-sm">
                Discovery complete (job #{discoveryJobId}): {indexed} indexed, {duplicates} duplicates skipped, {failed} failed.
              </p>
            )
          })() : null}
          {jobFailed ? (
            <Notice tone="error">
              Discovery failed (job #{discoveryJobId}): {discoveryJob.data?.error ?? "Unknown error"}
            </Notice>
          ) : null}
          <Button
            size="sm"
            disabled={
              busy ||
              jobActive ||
              jobDone ||
              (!createdPack && (!domainId || domainOptions.length === 0))
            }
            onClick={() =>
              createdPack
                ? queueDiscovery.mutate()
                : createPack.mutate({ selectedDomainId: Number(domainId) })
            }
          >
            {busy
              ? "Working…"
              : !createdPack
                ? "Create pack"
                : jobActive
                  ? "Discovery in progress…"
                  : jobDone
                    ? "Discovery complete"
                    : jobFailed
                      ? "Retry discovery"
                      : "Queue RAG discovery"}
          </Button>
        </div>
      ) : null}
    </div>
  )
}


export function HintPanel({
  onApply,
  onSkillSaved,
  onToolSaved,
  configBundleId = null,
}: HintPanelProps) {
  const storedHint = readStoredHint()
  const [intent, setIntent] = useState(storedHint?.intent ?? "")
  const [hintResult, setHintResult] = useState<HintResponse | null>(storedHint?.data ?? null)
  const [sourceText, setSourceText] = useState("")
  const [directIntent, setDirectIntent] = useState("")
  const [directSource, setDirectSource] = useState("")
  const [openToolGap, setOpenToolGap] = useState<string | null>(null)
  const [addedToolGaps, setAddedToolGaps] = useState<Set<string>>(() => new Set())
  const { isAdmin } = useAuth()
  const hint = useCatalogHint()
  const draft = useSkillDraft({ configBundleId, onSaved: onSkillSaved })

  const error = hint.error
  const message =
    isApiError(error) && error.status === 429
      ? `Too many requests.${error.retryAfter ? ` Try again in ${error.retryAfter}s.` : ""}`
      : error
        ? getErrorMessage(error)
        : null

  const activeHint = hint.data ?? hintResult
  const gaps: HintGap[] = activeHint ? (activeHint.gaps ?? []) : []
  const hintedPackIds: number[] = activeHint
    ? activeHint.knowledge_packs.map((p) => p.id)
    : []

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const trimmed = intent.trim()
    hint.mutate(trimmed, {
      onSuccess: (data) => {
        setHintResult(data)
        setOpenToolGap(null)
        setAddedToolGaps(new Set())
        storeHint({ intent: trimmed, data })
        onApply(data)
        if (data.draft_job_id) {
          draft.attachJob(data.draft_job_id)
        } else if (data.generated_skill) {
          draft.loadInlineDraft(data.generated_skill)
        }
      },
    })
  }

  function onDirectSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (draft.busy || directIntent.trim() === "") return
    draft.requestDraft({
      intent: directIntent.trim(),
      sourceText: directSource,
      knowledgePackIds: hintedPackIds,
    })
  }

  return (
    <section className="rounded-lg border border-hairline/30 p-5">
      <h2 className="font-serif text-2xl">Describe what you need</h2>
      <p className="mt-1 text-sm text-muted-foreground">
        The assistant picks a profile, skills, tools and knowledge packs for you. You can adjust
        the selection below.
      </p>

      <form onSubmit={onSubmit} className="mt-4 space-y-3">
        <textarea
          aria-label="What should the agent do?"
          value={intent}
          onChange={(event) => setIntent(event.target.value)}
          maxLength={1000}
          rows={3}
          placeholder="e.g. Draw architecture diagrams for our microservices and review Docker setups"
          className="w-full rounded-md border border-hairline/30 bg-transparent p-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={hint.isPending || intent.trim() === ""}>
            {hint.isPending ? "Thinking…" : "Suggest a setup"}
          </Button>
          <span className="font-mono text-xs text-muted-foreground">{intent.length}/1000</span>
        </div>
      </form>

      {message ? (
        <div className="mt-4">
          <Notice tone="error">{message}</Notice>
        </div>
      ) : null}

      {activeHint ? (
        <p className="mt-4 text-sm">
          {activeHint.reasoning || "Suggestion applied."}{" "}
          <span className="text-muted-foreground">
            ({activeHint.skills.length} skills, {activeHint.tools.length} tools,{" "}
            {activeHint.knowledge_packs.length} packs)
          </span>
        </p>
      ) : null}

      {gaps.length > 0 ? (
        <div className="mt-6 border-t border-hairline/15 pt-5">
          <h3 className="font-serif text-xl">Not in the catalog</h3>
          <p className="mt-1 text-sm text-muted-foreground">
            Your task needs these, but they don't exist yet.{" "}
            {configBundleId !== null
              ? "Drafts will be checked against this bundle's knowledge."
              : "Without a bundle the draft can't be checked against knowledge: add source text below, or edit an existing bundle."}
          </p>

          <details className="mt-3">
            <summary className="cursor-pointer text-sm">Add source text (optional)</summary>
            <label className="sr-only" htmlFor="draft-source-text">
              Source text for the draft
            </label>
            <textarea
              id="draft-source-text"
              rows={4}
              maxLength={20_000}
              value={sourceText}
              onChange={(event) => setSourceText(event.target.value)}
              placeholder="Paste documentation or notes the skill should be based on"
              className={areaClass}
            />
          </details>

          <ul className="mt-4 divide-y divide-hairline/15 border-y border-hairline/15">
            {gaps.map((gap) => {
              const gapKey = `${gap.kind}:${gap.name}`
              const isToolFormOpen = gap.kind === "tool" && openToolGap === gapKey
              const isToolAdded = gap.kind === "tool" && addedToolGaps.has(gapKey)

              return (
                <li key={gapKey} className="py-3">
                  <div className="flex flex-wrap items-start justify-between gap-4">
                    <div className="min-w-0 flex-1">
                      <p className="flex items-center gap-2">
                        <Chip>{gap.kind}</Chip>
                        <span className="font-medium">{gap.name}</span>
                      </p>
                      <p className="mt-1 text-sm text-muted-foreground">{gap.description}</p>
                      {gap.reason ? (
                        <p className="mt-1 text-xs text-muted-foreground">Why: {gap.reason}</p>
                      ) : null}
                    </div>

                    {gap.kind === "skill" ? (
                      <Button
                        variant="outline"
                        size="sm"
                        aria-label={`Create draft: ${gap.name}`}
                        disabled={draft.busy}
                        onClick={() =>
                          draft.requestDraft({
                            intent: `${gap.name}: ${gap.description}`,
                            sourceText,
                            knowledgePackIds: hintedPackIds,
                          })
                        }
                      >
                        Create draft
                      </Button>
                    ) : gap.kind === "tool" ? (
                      isToolAdded ? (
                        <span className="font-mono text-xs text-muted-foreground">Added</span>
                      ) : (
                        <Button
                          variant="outline"
                          size="sm"
                          aria-label={`Add tool: ${gap.name}`}
                          onClick={() => setOpenToolGap(isToolFormOpen ? null : gapKey)}
                        >
                          {isToolFormOpen ? "Cancel" : "Add tool"}
                        </Button>
                      )
                    ) : gap.kind === "pack" ? (
                      isAdmin ? (
                        <AdminPackGap gap={gap} />
                      ) : (
                        <p className="text-xs text-muted-foreground">An admin can create this pack and queue it for RAG discovery.</p>
                      )
                    ) : (
                      <p className="text-xs text-muted-foreground">An admin can add this item.</p>
                    )}
                  </div>

                  {isToolFormOpen ? (
                    <div className="mt-3 rounded-lg border border-hairline/30 p-4">
                      <ToolFields
                        initialName={gap.name}
                        initialDescription={gap.description}
                        onCreated={(toolId) => {
                          onToolSaved?.(toolId)
                          setAddedToolGaps((prev) => new Set(prev).add(gapKey))
                        }}
                        close={() => setOpenToolGap(null)}
                      />
                    </div>
                  ) : null}
                </li>
              )
            })}
          </ul>
        </div>
      ) : null}

      <div className="mt-6 border-t border-hairline/15 pt-5">
        <h3 className="font-serif text-xl">Draft a new skill</h3>
        <p className="mt-1 text-sm text-muted-foreground">
          Describe a skill that doesn't exist yet. The assistant researches it and writes a draft
          for you to review before anything is saved.{" "}
          {configBundleId !== null
            ? "It will draw on this bundle's knowledge."
            : "Without a bundle or source text the draft can't be checked against knowledge."}
        </p>

        <form onSubmit={onDirectSubmit} className="mt-3 space-y-3">
          <textarea
            aria-label="What should the new skill do?"
            value={directIntent}
            onChange={(event) => setDirectIntent(event.target.value)}
            maxLength={2000}
            rows={3}
            placeholder="e.g. Review Dockerfiles for security and image-size problems"
            className="w-full rounded-md border border-hairline/30 bg-transparent p-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
          <details>
            <summary className="cursor-pointer text-sm">Add source text (optional)</summary>
            <textarea
              aria-label="Source text for the new skill"
              value={directSource}
              onChange={(event) => setDirectSource(event.target.value)}
              maxLength={20_000}
              rows={4}
              placeholder="Paste documentation or notes the skill should be based on"
              className={areaClass}
            />
          </details>
          <div className="flex items-center gap-3">
            <Button type="submit" disabled={draft.busy || directIntent.trim() === ""}>
              {draft.phase.name === "requesting" ? "Sending…" : "Generate draft"}
            </Button>
            <span className="font-mono text-xs text-muted-foreground">
              {directIntent.length}/2000
            </span>
          </div>
        </form>
      </div>

      {draft.requestError ? (
        <div className="mt-4">
          <Notice tone="error">{draft.requestError}</Notice>
        </div>
      ) : null}

      <SkillDraftCard draft={draft} />
    </section>
  )
}
