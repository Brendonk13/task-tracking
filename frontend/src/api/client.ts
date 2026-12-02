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

/**
 * The reason a request was refused as invalid (422), from the first entry of the `detail`
 * list django-ninja sends, e.g. "bad minute". Pydantic starts the message of a validator that
 * raised with "Value error, ", which is its own wording and not the backend's, so that is
 * taken off. `undefined` when the body is not that shape.
 */
export function validationMessage(error: unknown): string | undefined {
  if (typeof error !== "object" || error === null || !("detail" in error)) return undefined
  const { detail } = error as { detail: unknown }
  if (!Array.isArray(detail)) return undefined
  const first: unknown = detail[0]
  if (typeof first !== "object" || first === null || !("msg" in first)) return undefined
  const { msg } = first as { msg: unknown }
  if (typeof msg !== "string" || msg === "") return undefined
  return msg.replace(/^Value error, /, "")
}
