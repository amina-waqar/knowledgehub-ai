export type Crumb = { label: string; title?: string; onSelect?: () => void }

// The last item is the current page; the others lead back up.
function Breadcrumb({ trail }: { trail: Crumb[] }) {
  return (
    <nav className="breadcrumb" aria-label="Breadcrumb">
      <ol>
        {trail.map((crumb, index) =>
          index === trail.length - 1 ? (
            <li key={index}>
              <span aria-current="page" title={crumb.label}>
                {crumb.label}
              </span>
            </li>
          ) : (
            <li key={index}>
              <button type="button" title={crumb.title ?? crumb.label} onClick={crumb.onSelect}>
                {crumb.label}
              </button>
            </li>
          )
        )}
      </ol>
    </nav>
  )
}

export default Breadcrumb
