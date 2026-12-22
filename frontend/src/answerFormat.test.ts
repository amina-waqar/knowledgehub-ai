import { describe, expect, it } from 'vitest'

import { parseAnswer, parseInline } from './answerFormat'

describe('answer blocks', () => {
  it('splits paragraphs on blank lines and keeps single line breaks', () => {
    expect(parseAnswer('one\ntwo\n\nthree')).toEqual([
      { kind: 'paragraph', text: 'one\ntwo' },
      { kind: 'paragraph', text: 'three' },
    ])
  })

  it('reads headings of any level as one heading kind', () => {
    expect(parseAnswer('# A\n### B ###')).toEqual([
      { kind: 'heading', text: 'A' },
      { kind: 'heading', text: 'B' },
    ])
  })

  it('reads numbered and bulleted lists, keeping the first number', () => {
    expect(parseAnswer('3. c\n4) d\n\n- x\n* y\n• z')).toEqual([
      { kind: 'list', ordered: true, start: 3, items: ['c', 'd'] },
      { kind: 'list', ordered: false, start: 1, items: ['x', 'y', 'z'] },
    ])
  })

  it('keeps numbering across blank lines between items', () => {
    const blocks = parseAnswer('1. a\n\n2. b')
    expect(blocks).toEqual([
      { kind: 'list', ordered: true, start: 1, items: ['a'] },
      { kind: 'list', ordered: true, start: 2, items: ['b'] },
    ])
  })

  it('joins an indented continuation to its item', () => {
    expect(parseAnswer('- first\n   more of first\n- second')).toEqual([
      { kind: 'list', ordered: false, start: 1, items: ['first more of first', 'second'] },
    ])
  })

  it('reads a fenced block as code, untouched', () => {
    expect(parseAnswer('```sql\nSELECT *\n  FROM t; -- **not bold**\n```')).toEqual([
      { kind: 'code', text: 'SELECT *\n  FROM t; -- **not bold**' },
    ])
  })

  it('leaves a fence that never closes as plain text', () => {
    expect(parseAnswer('```\nrm -rf /')).toEqual([{ kind: 'paragraph', text: '```\nrm -rf /' }])
  })

  it('does not treat bold text or a lone marker as a list', () => {
    expect(parseAnswer('**Note**: check\n-\n-5 degrees')).toEqual([
      { kind: 'paragraph', text: '**Note**: check\n-\n-5 degrees' },
    ])
  })

  it('treats CRLF like LF', () => {
    expect(parseAnswer('a\r\n\r\nb')).toEqual([
      { kind: 'paragraph', text: 'a' },
      { kind: 'paragraph', text: 'b' },
    ])
  })

  it('does not interpret tables, html or links: they stay paragraph text', () => {
    const text = '| a | b |\n|---|---|\n<div>x</div>\n[l](http://x)'
    expect(parseAnswer(text)).toEqual([{ kind: 'paragraph', text }])
  })

  it('returns nothing for an empty answer', () => {
    expect(parseAnswer('')).toEqual([])
  })
})

describe('inline formatting', () => {
  it('finds code and bold and keeps the text between', () => {
    expect(parseInline('Run `ls` and **wait** now')).toEqual([
      { kind: 'text', text: 'Run ' },
      { kind: 'code', text: 'ls' },
      { kind: 'text', text: ' and ' },
      { kind: 'bold', text: 'wait' },
      { kind: 'text', text: ' now' },
    ])
  })

  it('leaves unmatched markers as text', () => {
    expect(parseInline('a ** b ` c')).toEqual([{ kind: 'text', text: 'a ** b ` c' }])
  })

  it('does not look for markup inside code', () => {
    expect(parseInline('`**x**`')).toEqual([{ kind: 'code', text: '**x**' }])
  })
})
