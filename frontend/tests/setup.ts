import "@testing-library/jest-dom/vitest"
import { cleanup } from "@testing-library/react"
import { clearSession } from "../src/auth/session"
import { server } from "./server"

beforeAll(() => server.listen({ onUnhandledRequest: "error" }))

afterEach(() => {
  cleanup()
  server.resetHandlers()
  clearSession()
  localStorage.clear()
  sessionStorage.clear()
})

afterAll(() => server.close())