import { formatLocal, formatUtc, parseServerTime } from '../format'

// A time in the viewer's zone, named, with the UTC time as a tooltip.
function Timestamp({ value }: { value: string | null | undefined }) {
  if (!value) {
    return <>—</>
  }
  const moment = parseServerTime(value)
  if (Number.isNaN(moment.getTime())) {
    return <>{value}</>
  }
  return (
    <time dateTime={moment.toISOString()} title={formatUtc(value)}>
      {formatLocal(value)}
    </time>
  )
}

export default Timestamp
