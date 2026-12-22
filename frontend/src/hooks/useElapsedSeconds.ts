import { useEffect, useState } from 'react'

// Seconds since the component appeared. Shown while waiting, because it is the
// one thing about the progress that is actually known.
export function useElapsedSeconds() {
  const [seconds, setSeconds] = useState(0)

  useEffect(() => {
    const started = Date.now()
    const timer = setInterval(
      () => setSeconds(Math.floor((Date.now() - started) / 1000)),
      1000
    )
    return () => clearInterval(timer)
  }, [])

  return seconds
}
