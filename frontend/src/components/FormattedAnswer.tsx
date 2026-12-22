import { parseAnswer, parseInline } from '../answerFormat'

function Inline({ text }: { text: string }) {
  return (
    <>
      {parseInline(text).map((part, index) =>
        part.kind === 'code' ? (
          <code key={index}>{part.text}</code>
        ) : part.kind === 'bold' ? (
          <strong key={index}>{part.text}</strong>
        ) : (
          part.text
        )
      )}
    </>
  )
}

// Every string below reaches the page as a React text child, which escapes it.
// There is no innerHTML and no link element, whatever the model wrote.
function FormattedAnswer({ text }: { text: string }) {
  return (
    <div className="answer-text">
      {parseAnswer(text).map((block, index) => {
        switch (block.kind) {
          case 'heading':
            return (
              <h4 key={index}>
                <Inline text={block.text} />
              </h4>
            )
          case 'code':
            return (
              <pre key={index}>
                <code>{block.text}</code>
              </pre>
            )
          case 'list': {
            const items = block.items.map((item, at) => (
              <li key={at}>
                <Inline text={item} />
              </li>
            ))
            return block.ordered ? (
              <ol key={index} start={block.start}>
                {items}
              </ol>
            ) : (
              <ul key={index}>{items}</ul>
            )
          }
          default:
            return (
              <p key={index}>
                <Inline text={block.text} />
              </p>
            )
        }
      })}
    </div>
  )
}

export default FormattedAnswer
