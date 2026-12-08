import { Link } from "react-router"
import { useAuth } from "@/auth/useAuth"
import { Button } from "@/components/ui/button"
import { APP_NAME } from "@/lib/brand"

const steps = [
  {
    number: "01",
    title: "Choose a task",
    description: "Describe what your agent needs to do. Start from a clear, specific job.",
  },
  {
    number: "02",
    title: "Ground it in sources",
    description: "Select indexed knowledge packs. Generated skills include links to the sources used.",
  },
  {
    number: "03",
    title: "Build and export",
    description: "Assemble agents, skills and tools into a bundle, then download it as a ZIP.",
  },
]

export function HomePage() {
  const { isAuthenticated } = useAuth()

  return (
    <div className="min-h-screen overflow-hidden bg-background">
      <header className="border-b border-hairline/15">
        <div className="mx-auto flex h-16 max-w-7xl items-center justify-between px-5 sm:px-8">
          <Link to="/" className="font-serif text-lg tracking-tight" aria-label={`${APP_NAME} home`}>
            {APP_NAME}<span className="text-red">.</span>
          </Link>
          <nav className="flex items-center gap-3" aria-label="Main navigation">
            <Link
              to={isAuthenticated ? "/profile" : "/login"}
              className="hidden text-sm text-muted-foreground transition-colors hover:text-foreground sm:inline"
            >
              {isAuthenticated ? "Your workspace" : "Log in"}
            </Link>
            <Button asChild size="sm">
              <Link to={isAuthenticated ? "/config" : "/signup"}>
                {isAuthenticated ? "Open configurator" : "Get started"}
              </Link>
            </Button>
          </nav>
        </div>
      </header>

      <main>
        <section className="mx-auto grid max-w-7xl items-center gap-14 px-5 py-16 sm:px-8 sm:py-24 lg:grid-cols-[1.05fr_0.95fr] lg:gap-20 lg:py-28">
          <div>
            <p className="mb-6 flex items-center gap-3 font-mono text-[11px] uppercase tracking-[0.2em] text-muted-foreground">
              <span className="h-px w-8 bg-red" aria-hidden="true" />
              Agent configuration workspace
            </p>
            <h1 className="max-w-2xl text-5xl leading-[1.02] tracking-tight sm:text-6xl lg:text-[4.5rem]">
              Give your agents a <span className="text-red">grounded</span> starting point.
            </h1>
            <p className="mt-7 max-w-xl text-base leading-7 text-muted-foreground sm:text-lg sm:leading-8">
              Build reusable agent bundles from skills, tools and indexed documentation. Drafted skills link back to the sources they use, so you can review the material before exporting.
            </p>
            <div className="mt-9 flex flex-wrap items-center gap-4">
              <Button asChild size="lg">
                <Link to={isAuthenticated ? "/config" : "/signup"}>
                  {isAuthenticated ? "Open configurator" : "Create an account"}
                  <span aria-hidden="true">→</span>
                </Link>
              </Button>
              <Link
                to={isAuthenticated ? "/profile" : "/login"}
                className="px-2 py-2 text-sm text-muted-foreground underline decoration-hairline/40 underline-offset-4 transition-colors hover:text-foreground"
              >
                {isAuthenticated ? "View your workspace" : "Already have an account? Log in"}
              </Link>
            </div>
            <p className="mt-8 font-mono text-[11px] uppercase tracking-[0.13em] text-muted-foreground">
              Prepare locally · Review sources · Export a portable bundle
            </p>
          </div>

          <div className="relative">
            <div className="absolute -inset-5 -rotate-2 border border-hairline/10" aria-hidden="true" />
            <div className="relative border border-hairline/20 bg-card p-5 shadow-[0_18px_55px_-36px_hsl(var(--ink)/0.35)] sm:p-7">
              <div className="flex items-start justify-between gap-4 border-b border-hairline/15 pb-5">
                <div>
                  <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">Example workflow</p>
                  <h2 className="mt-2 font-serif text-2xl">Kernel development assistant</h2>
                </div>
                <span className="border border-hairline/20 px-2 py-1 font-mono text-[10px] uppercase tracking-wide text-muted-foreground">Bundle</span>
              </div>

              <div className="space-y-0 py-2">
                <div className="flex gap-4 border-b border-hairline/10 py-5">
                  <span className="font-mono text-xs text-red">01</span>
                  <div>
                    <p className="text-sm font-medium">Task</p>
                    <p className="mt-1 text-sm leading-6 text-muted-foreground">Explain kernel driver concepts and guide implementation.</p>
                  </div>
                </div>
                <div className="flex gap-4 border-b border-hairline/10 py-5">
                  <span className="font-mono text-xs text-red">02</span>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium">Indexed source</p>
                    <div className="mt-2 flex items-center gap-2 text-xs text-muted-foreground">
                      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-red" aria-hidden="true" />
                      Linux kernel documentation
                    </div>
                  </div>
                  <span className="self-center font-mono text-[10px] uppercase text-muted-foreground">retrieved</span>
                </div>
                <div className="flex gap-4 py-5">
                  <span className="font-mono text-xs text-red">03</span>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium">Generated skill</p>
                    <div className="mt-2 border-l-2 border-red/40 bg-red-wash/60 px-3 py-2.5">
                      <p className="font-mono text-[11px] text-accent-subtle-foreground">SKILL.md · ## Sources</p>
                      <p className="mt-1 text-xs leading-5 text-muted-foreground">Instructions with references to the retrieved documentation.</p>
                    </div>
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-between border-t border-hairline/15 pt-4">
                <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">Ready to export</span>
                <span className="inline-flex items-center gap-2 text-xs font-medium">
                  <span className="h-1.5 w-1.5 rounded-full bg-red" aria-hidden="true" />
                  ZIP bundle
                </span>
              </div>
            </div>
            <p className="relative mt-4 text-right font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
              A product flow, not a generated promise
            </p>
          </div>
        </section>

        <section className="border-y border-hairline/15 bg-secondary/55">
          <div className="mx-auto max-w-7xl px-5 py-14 sm:px-8 sm:py-16">
            <div className="mb-9 flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
              <div>
                <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-red">How it works</p>
                <h2 className="mt-3 text-3xl sm:text-4xl">From a task to a portable bundle.</h2>
              </div>
              <p className="max-w-md text-sm leading-6 text-muted-foreground">
                Retrieval happens while you prepare the configuration. The exported bundle carries the resulting skill files and does not need this platform's RAG API at runtime.
              </p>
            </div>
            <div className="grid gap-0 md:grid-cols-3">
              {steps.map((step, index) => (
                <article key={step.number} className={`border-t border-hairline/25 py-6 md:pr-8 ${index > 0 ? "md:border-l md:pl-8" : ""}`}>
                  <span className="font-mono text-xs text-red">{step.number}</span>
                  <h3 className="mt-4 text-xl">{step.title}</h3>
                  <p className="mt-2 max-w-sm text-sm leading-6 text-muted-foreground">{step.description}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section className="mx-auto grid max-w-7xl gap-8 px-5 py-14 sm:px-8 sm:py-16 md:grid-cols-[1fr_auto] md:items-center">
          <div className="max-w-3xl">
            <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-red">Grounding has limits</p>
            <h2 className="mt-3 text-2xl sm:text-3xl">No relevant sources? The draft should say so.</h2>
            <p className="mt-3 max-w-2xl text-sm leading-6 text-muted-foreground">
              A pack can be indexed and still have nothing useful for a particular task. In that case, the system reports that relevant sources were not found instead of presenting an unsupported skill as grounded.
            </p>
          </div>
          <div className="border-l-2 border-red/50 bg-card px-4 py-3 md:w-72">
            <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">Draft status</p>
            <p className="mt-2 text-sm font-medium">No relevant indexed sources</p>
            <p className="mt-1 text-xs leading-5 text-muted-foreground">Choose another pack or run source discovery.</p>
          </div>
        </section>
      </main>

      <footer className="border-t border-hairline/15">
        <div className="mx-auto flex max-w-7xl flex-col gap-2 px-5 py-6 font-mono text-[10px] uppercase tracking-[0.13em] text-muted-foreground sm:flex-row sm:items-center sm:justify-between sm:px-8">
          <span>{APP_NAME}</span>
          <span>Configure · Ground · Export</span>
        </div>
      </footer>
    </div>
  )
}
