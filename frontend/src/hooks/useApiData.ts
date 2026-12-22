import { useCallback, useEffect, useState } from 'react'

import { messageOf, type ApiClient } from '../api'

type Result<T> = { key: string; data?: T; error?: string }

// GET `path` and keep the answer. A request that is no longer wanted (the path
// changed, or the component went away) is cancelled, and its answer can never
// replace a newer one. A null path loads nothing.
export function useApiData<T>(client: ApiClient, path: string | null) {
  const [version, setVersion] = useState(0)
  const [result, setResult] = useState<Result<T> | null>(null)
  const key = path === null ? null : `${version} ${path}`

  useEffect(() => {
    if (path === null || key === null) {
      return
    }

    const controller = new AbortController()

    client.request<T>(path, { signal: controller.signal }).then(
      (data) => {
        if (!controller.signal.aborted) {
          setResult({ key, data })
        }
      },
      (error) => {
        if (!controller.signal.aborted) {
          setResult({ key, error: messageOf(error) })
        }
      }
    )

    return () => controller.abort()
  }, [client, path, key])

  const current = result !== null && result.key === key ? result : null

  return {
    data: current?.data,
    // The last answer, to keep on screen while the next one loads.
    previous: result?.data,
    error: current?.error ?? '',
    isLoading: key !== null && current === null,
    reload: useCallback(() => setVersion((value) => value + 1), []),
  }
}
