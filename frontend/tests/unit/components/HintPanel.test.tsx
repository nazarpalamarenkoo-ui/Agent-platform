import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { http as mock, HttpResponse } from "msw"
import { setToken } from "@/auth/session"
import { HintPanel } from "@/components/builder/HintPanel"
import type { HintResponse, MySkillRead } from "@/types/Index"
import { server } from "../../server"

const BASE = "http://localhost:8000"

const hint: HintResponse = {
  agent_profile: null,
  skills: [],
  tools: [],
  knowledge_packs: [],
  reasoning: "Docker-related task.",
  gaps: [
    { kind: "skill", name: "Docker review", description: "Reviews Docker setups", reason: "No skill covers Dockerfiles" },
    { kind: "tool", name: "Grafana", description: "Dashboards", reason: "Needed for metrics" },
    { kind: "pack", name: "SRE handbook", description: "Runbooks", reason: "No ops knowledge" },
  ],
}

const draftResult = {
  skill_name: "Docker review",
  description: "Reviews Docker setups",
  content: "# Docker\nCheck base images.",
  grounded: false,
  sources: [],
  used_packs: [],
  warnings: ["Verify image names"],
}

const savedSkill: MySkillRead = {
  id: 77,
  skill_name: "Docker review v2",
  description: "Reviews Docker setups",
  content_hash: "h",
  visibility: "private",
  archived_at: null,
  content: draftResult.content,
  created_at: "2026-10-12T10:00:00Z",
  updated_at: "2026-10-12T10:00:00Z",
}

// stored job_id persists across tests unless cleared
beforeEach(() => sessionStorage.clear())

function renderPanel(props: Partial<Parameters<typeof HintPanel>[0]> = {}) {
  const onApply = vi.fn()
  const onSkillSaved = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <HintPanel onApply={onApply} onSkillSaved={onSkillSaved} {...props} />
    </QueryClientProvider>,
  )
  return { onApply, onSkillSaved, user: userEvent.setup() }
}

async function askHint(user: ReturnType<typeof userEvent.setup>, response: HintResponse = hint) {
  server.use(mock.post(`${BASE}/catalog/hint`, () => HttpResponse.json(response)))
  await user.type(screen.getByLabelText("What should the agent do?"), "review docker")
  await user.click(screen.getByRole("button", { name: "Suggest a setup" }))
  await screen.findByText(/Docker-related task/)
}

describe('HintPanel: "Not in the catalog" section', () => {
  it("is not shown when there are no gaps", async () => {
    const { user } = renderPanel()

    await askHint(user, { ...hint, gaps: [] })

    expect(screen.queryByText("Not in the catalog")).not.toBeInTheDocument()
  })

  it("does not crash if backend omits gaps", async () => {
    const { user } = renderPanel()
    const { gaps: _gaps, ...withoutGaps } = hint

    await askHint(user, withoutGaps)

    expect(screen.queryByText("Not in the catalog")).not.toBeInTheDocument()
  })

  it("shows draft and tool actions and explains that admins add pack gaps", async () => {
    const { user } = renderPanel()

    await askHint(user)

    expect(screen.getByText("Not in the catalog")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Create draft: Docker review" })).toBeEnabled()
    expect(screen.getByRole("button", { name: "Add tool: Grafana" })).toBeEnabled()
    expect(screen.getByText("An admin can create this pack and queue it for RAG discovery.")).toBeInTheDocument()
  })

  it("lets an admin create a suggested pack and queues discovery only once", async () => {
    let queued = 0
    server.use(
      mock.get(`${BASE}/users/me`, () => HttpResponse.json({
        id: 5,
        username: "demo-admin",
        email: "demo-admin@example.local",
        role: "admin",
        tokens_used: 0,
        token_limit: 500_000,
      })),
      mock.get(`${BASE}/domains`, () => HttpResponse.json([
        { id: 12, slug: "ops", name: "Operations", description: "Operations docs", parent_domain_id: null, children: [] },
      ])),
      mock.post(`${BASE}/knowledge-packs`, () => HttpResponse.json({
        id: 44,
        name: "SRE handbook",
        slug: "sre-handbook",
        domain_id: 12,
        description: "Runbooks",
        version: 1,
      }, { status: 201 })),
      mock.post(`${BASE}/knowledge/ingest/web`, () => {
        queued += 1
        return HttpResponse.json({ job_id: 88, status: "pending" }, { status: 202 })
      }),
      mock.get(`${BASE}/knowledge/ingest/jobs/88`, () => HttpResponse.json({
        id: 88,
        job_type: "discovery_ingest",
        status: "pending",
        result: null,
        error: null,
        created_at: "2026-12-07T12:00:00Z",
        started_at: null,
        finished_at: null,
      })),
    )
    setToken("demo-admin-token")
    const { user } = renderPanel()
    await askHint(user)

    await user.click(screen.getByRole("button", { name: "Create pack and index" }))
    await user.selectOptions(await screen.findByLabelText("Knowledge domain for SRE handbook"), "12")
    await user.click(screen.getByRole("button", { name: "Create pack" }))
    await user.click(await screen.findByRole("button", { name: "Queue RAG discovery" }))

    expect(await screen.findByText(/RAG discovery is pending \(job #88\)/)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Discovery in progress…" })).toBeDisabled()
    expect(queued).toBe(1)
  })

  it("lets any user add a custom tool directly from a tool gap", async () => {
    const toolBodies: unknown[] = []
    server.use(
      mock.post(`${BASE}/my/tools`, async ({ request }) => {
        toolBodies.push(await request.json())
        return HttpResponse.json(
          {
            tool: {
              id: 55,
              tool_name: "Grafana",
              description: "Dashboards",
              url: "https://grafana.example.com/mcp",
              auth_type: "none",
              auth_description: null,
              archived_at: null,
              created_at: "2026-10-12T10:00:00Z",
              updated_at: "2026-10-12T10:00:00Z",
            },
            warnings: [],
          },
          { status: 201 },
        )
      }),
    )
    const onToolSaved = vi.fn()
    const { user } = renderPanel({ onToolSaved })

    await askHint(user)
    await user.click(screen.getByRole("button", { name: "Add tool: Grafana" }))

    expect(screen.getByLabelText("Tool name")).toHaveValue("Grafana")
    expect(screen.getByLabelText("Description")).toHaveValue("Dashboards")

    await user.type(screen.getByLabelText("URL"), "https://grafana.example.com/mcp")
    await user.click(screen.getByRole("button", { name: "Create tool" }))

    expect(await screen.findByText("Added")).toBeInTheDocument()
    expect(onToolSaved).toHaveBeenCalledWith(55)
    expect(toolBodies).toEqual([
      {
        tool_name: "Grafana",
        description: "Dashboards",
        url: "https://grafana.example.com/mcp",
        auth_type: "none",
        auth_description: null,
      },
    ])
  })

  it("preserves generated inline skill draft and hint gaps across unmount/remount (tab switches)", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    })
    const onApply = vi.fn()
    const onSkillSaved = vi.fn()
    const user = userEvent.setup()

    const { unmount } = render(
      <QueryClientProvider client={client}>
        <HintPanel onApply={onApply} onSkillSaved={onSkillSaved} />
      </QueryClientProvider>,
    )

    await askHint(user, { ...hint, generated_skill: draftResult })
    expect(await screen.findByRole("region", { name: "Skill draft" })).toBeInTheDocument()

    // Simulate switching away to another tab/page and coming back
    unmount()

    render(
      <QueryClientProvider client={client}>
        <HintPanel onApply={onApply} onSkillSaved={onSkillSaved} />
      </QueryClientProvider>,
    )

    expect(screen.getByText("Not in the catalog")).toBeInTheDocument()
    const card = screen.getByRole("region", { name: "Skill draft" })
    expect(within(card).getByLabelText("Skill name")).toHaveValue("Docker review")
  })
})

describe("HintPanel: skill draft", () => {
  it("flows from gap to saved skill", async () => {
    const bodies: unknown[] = []
    const confirmBodies: unknown[] = []
    server.use(
      mock.post(`${BASE}/my/skills/drafts`, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json({ job_id: 9, status: "pending" }, { status: 202 })
      }),
      mock.get(`${BASE}/my/skills/drafts/9`, () =>
        HttpResponse.json({ job_id: 9, status: "done", error: null, draft: draftResult }),
      ),
      mock.post(`${BASE}/my/skills/drafts/9/confirm`, async ({ request }) => {
        confirmBodies.push(await request.json())
        return HttpResponse.json(savedSkill, { status: 201 })
      }),
    )
    const { user, onSkillSaved } = renderPanel()
    await askHint(user)

    await user.type(screen.getByLabelText("Source text for the draft"), "Use official docs")
    await user.click(screen.getByRole("button", { name: "Create draft: Docker review" }))

    // draft is ready: displays unverified badge and warning
    const card = await screen.findByRole("region", { name: "Skill draft" })
    expect(within(card).getByText("Unverified")).toBeInTheDocument()
    expect(within(card).getByText("Verify image names")).toBeInTheDocument()
    expect(bodies).toEqual([
      { intent: "Docker review: Reviews Docker setups", source_text: "Use official docs" },
    ])
    // while a draft is open, another draft cannot be requested
    expect(screen.getByRole("button", { name: "Create draft: Docker review" })).toBeDisabled()

    // user edits the name and saves
    const name = within(card).getByLabelText("Skill name")
    await user.clear(name)
    await user.type(name, "Docker review v2")
    await user.click(within(card).getByRole("button", { name: "Save as my skill" }))

    expect(await within(card).findByText(/Saved "Docker review v2" as your private skill/)).toBeInTheDocument()
    expect(confirmBodies).toEqual([
      { skill_name: "Docker review v2", description: "Reviews Docker setups", content: draftResult.content },
    ])
    expect(onSkillSaved).toHaveBeenCalledWith(savedSkill)
  })

  it("passes config_bundle_id when editing a bundle and explains it", async () => {
    const bodies: unknown[] = []
    server.use(
      mock.post(`${BASE}/my/skills/drafts`, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json({ job_id: 9, status: "pending" }, { status: 202 })
      }),
      mock.get(`${BASE}/my/skills/drafts/9`, () =>
        HttpResponse.json({
          job_id: 9,
          status: "done",
          error: null,
          draft: { ...draftResult, grounded: true, sources: ["handbook.md"], warnings: [] },
        }),
      ),
    )
    const { user } = renderPanel({ configBundleId: 5 })
    await askHint(user)
    expect(screen.getByText(/checked against this bundle's knowledge/)).toBeInTheDocument()

    await user.click(screen.getByRole("button", { name: "Create draft: Docker review" }))

    const card = await screen.findByRole("region", { name: "Skill draft" })
    expect(within(card).getByText("Grounded in knowledge")).toBeInTheDocument()
    expect(within(card).getByText("handbook.md")).toBeInTheDocument()
    expect(bodies).toEqual([{ intent: "Docker review: Reviews Docker setups", config_bundle_id: 5 }])
  })

  it("shows a human-readable message when the queue is unavailable (503)", async () => {
    server.use(
      mock.post(`${BASE}/my/skills/drafts`, () =>
        HttpResponse.json({ detail: "Queue unavailable" }, { status: 503 }),
      ),
    )
    const { user } = renderPanel()
    await askHint(user)

    await user.click(screen.getByRole("button", { name: "Create draft: Docker review" }))

    expect(await screen.findByText(/generation queue is temporarily unavailable/)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Create draft: Docker review" })).toBeEnabled()
  })

  it("Read toggle shows plain text for review without editing", async () => {
    server.use(
      mock.post(`${BASE}/my/skills/drafts`, () =>
        HttpResponse.json({ job_id: 9, status: "pending" }, { status: 202 }),
      ),
      mock.get(`${BASE}/my/skills/drafts/9`, () =>
        HttpResponse.json({ job_id: 9, status: "done", error: null, draft: draftResult }),
      ),
    )
    const { user } = renderPanel()
    await askHint(user)
    await user.click(screen.getByRole("button", { name: "Create draft: Docker review" }))
    const card = await screen.findByRole("region", { name: "Skill draft" })

    await user.click(within(card).getByRole("button", { name: "Read" }))

    expect(within(card).getByLabelText("Draft content")).toHaveTextContent("Check base images.")
    expect(within(card).queryByRole("textbox", { name: "Content" })).not.toBeInTheDocument()
  })

  it("renders compile-time generated_skill from hint response and saves it directly", async () => {
    let createdBody: unknown = null
    server.use(
      mock.post(`${BASE}/catalog/hint`, () =>
        HttpResponse.json({
          ...hint,
          generated_skill: {
            ...draftResult,
            grounded: true,
            sources: ["docker-pack (https://docs.docker.com/compose/)"],
            used_packs: [{ id: 10, slug: "docker-pack", name: "Docker Pack", domain_id: 5 }],
          },
        }),
      ),
      mock.post(`${BASE}/my/skills`, async ({ request }) => {
        createdBody = await request.json()
        return HttpResponse.json(savedSkill)
      }),
    )

    const { user, onSkillSaved } = renderPanel()
    await user.type(screen.getByRole("textbox", { name: "What should the agent do?" }), "docker compose")
    await user.click(screen.getByRole("button", { name: "Suggest a setup" }))

    const card = await screen.findByRole("region", { name: "Skill draft" })
    expect(within(card).getByText("Grounded in knowledge")).toBeInTheDocument()
    expect(within(card).getByText("docker-pack (https://docs.docker.com/compose/)")).toBeInTheDocument()

    await user.click(within(card).getByRole("button", { name: "Save as my skill" }))

    await screen.findByText(/Saved "Docker review v2"/)
    expect(createdBody).toEqual({
      skill_name: "Docker review",
      description: "Reviews Docker setups",
      content: "# Docker\nCheck base images.",
      domain_ids: [5],
    })
    expect(onSkillSaved).toHaveBeenCalledWith(savedSkill)
  })

  it("attaches async draft_job_id from hint response and polls until ready", async () => {
    server.use(
      mock.post(`${BASE}/catalog/hint`, () =>
        HttpResponse.json({
          ...hint,
          draft_job_id: 901,
        }),
      ),
      mock.get(`${BASE}/my/skills/drafts/901`, () =>
        HttpResponse.json({
          job_id: 901,
          status: "done",
          error: null,
          draft: { ...draftResult, grounded: true },
        }),
      ),
    )

    const { user } = renderPanel()
    await user.type(screen.getByRole("textbox", { name: "What should the agent do?" }), "docker async")
    await user.click(screen.getByRole("button", { name: "Suggest a setup" }))

    const card = await screen.findByRole("region", { name: "Skill draft" })
    expect(await within(card).findByText("Grounded in knowledge")).toBeInTheDocument()
  })
})
