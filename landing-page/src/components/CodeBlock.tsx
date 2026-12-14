import { useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { CheckIcon, CopyIcon } from './Icons'
import './CodeBlock.css'

// Strings (keys when followed by a colon), JSON/Python literals, and numbers.
const TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|\b(?:true|false|null|True|False|None)\b|-?\b\d+(?:\.\d+)?\b/g

function highlight(code: string): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0
  for (const match of code.matchAll(TOKEN)) {
    const [text, quoted, colon] = match
    if (match.index > last) out.push(code.slice(last, match.index))
    if (quoted) {
      out.push(
        <span key={match.index} className={colon ? 'tk-key' : 'tk-str'}>
          {quoted}
        </span>,
      )
      if (colon) out.push(colon)
    } else {
      out.push(
        <span key={match.index} className="tk-lit">
          {text}
        </span>,
      )
    }
    last = match.index + text.length
  }
  out.push(code.slice(last))
  return out
}

export function CopyButton({ text, idle, done }: { text: string; idle: string; done: string }) {
  const [copied, setCopied] = useState(false)
  const timer = useRef<number | undefined>(undefined)

  const copy = async () => {
    await navigator.clipboard.writeText(text)
    setCopied(true)
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setCopied(false), 1600)
  }

  return (
    <>
      <button type="button" className="code-copy" data-copied={copied || undefined} onClick={copy}>
        {copied ? <CheckIcon /> : <CopyIcon />}
        {/* Both labels stay in the DOM; CodeBlock.css stacks them so the button keeps the wider one's width. */}
        <span className="code-copy-label">
          <span hidden={copied}>{idle}</span>
          <span hidden={!copied}>{done}</span>
        </span>
      </button>
      {/* Outside the button, and empty when idle, so only the confirmation is announced. */}
      <span className="sr-only" aria-live="polite">
        {copied ? done : ''}
      </span>
    </>
  )
}

type CodeBlockProps = {
  label: ReactNode
  code: string
  // 'prompt' wraps like prose, 'sh' gets a "$" marker, 'data' is highlighted, 'plain' is left alone.
  kind: 'prompt' | 'sh' | 'data' | 'plain'
  copy?: { idle: string; done: string }
}

export function CodeBlock({ label, code, kind, copy }: CodeBlockProps) {
  return (
    <div className="code">
      <div className="code-head">
        <span className="code-label">{label}</span>
        {copy && <CopyButton text={code} idle={copy.idle} done={copy.done} />}
      </div>
      {/* Focusable so the keyboard can scroll it; a prompt wraps and never scrolls. */}
      <pre className={`code-body is-${kind}`} tabIndex={kind === 'prompt' ? undefined : 0}>
        {kind === 'sh' && (
          <span className="code-marker" aria-hidden="true">
            ${' '}
          </span>
        )}
        <code>{kind === 'data' ? highlight(code) : code}</code>
      </pre>
    </div>
  )
}
