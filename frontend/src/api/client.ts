import createClient from "openapi-fetch"
import type { paths } from "./schema.d.ts"

export const api = createClient<paths>({
  baseUrl: window.location.origin,
  // Resolve fetch lazily so interceptors installed after module load (MSW in tests) are honoured.
  fetch: (input) => globalThis.fetch(input),
})

/** Returns `data` from an openapi-fetch result, or throws `message` on an error/empty body. */
export function unwrap<T>(result: { data?: T; error?: unknown }, message: string): T {
  if (result.error !== undefined || result.data === undefined) {
    throw new Error(message)
  }
  return result.data
}

/**
 * The `detail` the backend put on an error response, if it put one there. Its 400s and 502s
 * say exactly what went wrong ("base is not an ancestor of head…", what `gh` printed, that
 * Linear could not be asked), and that sentence is worth more to a person than a generic failure.
 */
export function errorDetail(error: unknown): string | undefined {
  if (typeof error === "object" && error !== null && "detail" in error) {
    const { detail } = error as { detail: unknown }
    if (typeof detail === "string" && detail !== "") return detail
  }
  return undefined
}
