// The model's answer is untrusted text. This turns a small, fixed set of
// Markdown shapes into blocks; anything else stays text. Nothing here produces
// HTML: the blocks are drawn as React elements, which escape their text, so a
// tag or script in the answer is shown, never run. Links are not recognised, so
// "[x](javascript:...)" stays as the literal characters.

export type Block =
  | { kind: 'paragraph'; text: string }
  | { kind: 'heading'; text: string }
  | { kind: 'list'; ordered: boolean; start: number; items: string[] }
  | { kind: 'code'; text: string }

export type Inline = { kind: 'text' | 'code' | 'bold'; text: string }

const FENCE = /^\s*```/
const HEADING = /^\s{0,3}#{1,6}\s+(\S.*?)\s*#*\s*$/
const ORDERED = /^\s*(\d{1,3})[.)]\s+(\S.*)$/
const BULLET = /^\s*[-*•]\s+(\S.*)$/
const INDENTED = /^\s{2,}\S/

export function parseAnswer(answer: string): Block[] {
  const lines = answer.replace(/\r\n?/g, '\n').split('\n')
  const blocks: Block[] = []
  let paragraph: string[] = []
  let list: Extract<Block, { kind: 'list' }> | null = null

  const flushParagraph = () => {
    if (paragraph.length > 0) {
      blocks.push({ kind: 'paragraph', text: paragraph.join('\n') })
      paragraph = []
    }
  }

  for (let index = 0; index < lines.length; index++) {
    const line = lines[index]

    if (FENCE.test(line)) {
      const close = lines.findIndex((candidate, at) => at > index && FENCE.test(candidate))
      // A fence that never closes is not a code block: keep it as plain text.
      if (close !== -1) {
        flushParagraph()
        list = null
        blocks.push({ kind: 'code', text: lines.slice(index + 1, close).join('\n') })
        index = close
        continue
      }
    }

    if (line.trim() === '') {
      flushParagraph()
      list = null
      continue
    }

    const heading = HEADING.exec(line)
    if (heading) {
      flushParagraph()
      list = null
      blocks.push({ kind: 'heading', text: heading[1] })
      continue
    }

    const ordered = ORDERED.exec(line)
    const bullet = ordered ? null : BULLET.exec(line)
    if (ordered || bullet) {
      flushParagraph()
      const isOrdered = ordered !== null
      if (!list || list.ordered !== isOrdered) {
        list = { kind: 'list', ordered: isOrdered, start: ordered ? Number(ordered[1]) : 1, items: [] }
        blocks.push(list)
      }
      list.items.push((ordered ?? bullet)![ordered ? 2 : 1])
      continue
    }

    // An indented line under a list item continues that item.
    if (list && INDENTED.test(line)) {
      list.items[list.items.length - 1] += ` ${line.trim()}`
      continue
    }

    list = null
    paragraph.push(line)
  }

  flushParagraph()
  return blocks
}

const INLINE = /(`[^`\n]+`|\*\*(?=\S)[^\n]*?\S\*\*)/g

export function parseInline(text: string): Inline[] {
  const parts: Inline[] = []
  let last = 0

  for (const match of text.matchAll(INLINE)) {
    const token = match[0]
    if (match.index > last) {
      parts.push({ kind: 'text', text: text.slice(last, match.index) })
    }
    parts.push(
      token.startsWith('`')
        ? { kind: 'code', text: token.slice(1, -1) }
        : { kind: 'bold', text: token.slice(2, -2) }
    )
    last = match.index + token.length
  }

  if (last < text.length) {
    parts.push({ kind: 'text', text: text.slice(last) })
  }
  return parts
}
