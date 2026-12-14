import { useEffect, useRef, useState } from 'react'
import type { PointerEvent } from 'react'
import type { Lang } from '../prefs'
import { walkthrough } from '../content/site'
import { CodeBlock } from './CodeBlock'
import { ArrowRight } from './Icons'
import { Rich } from './Rich'
import './Walkthrough.css'

function VoiceGlyph() {
  return (
    <svg width="11" height="13" viewBox="0 0 13 16" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round">
      <circle cx="1.6" cy="8" r="1.3" fill="currentColor" stroke="none" />
      <path d="M4.3 5.75a3.5 3.5 0 0 1 0 4.5M7 3.5a7 7 0 0 1 0 9M9.65 1.25a10.5 10.5 0 0 1 0 13.5" />
    </svg>
  )
}

function DocGlyph() {
  return (
    <svg className="wx-doc" width="15" height="20" viewBox="0 0 21 28">
      <path d="M.5.5h13l7 7v20H.5z" />
      <path d="M13.5.5v7h7" />
    </svg>
  )
}

function FileCard({ name, size }: { name: string; size: string }) {
  return (
    <span className="wx-bubble wx-file">
      <span>
        <b>{name}</b>
        <small>{size}</small>
      </span>
      <DocGlyph />
    </span>
  )
}

type WindowProps = {
  lang: Lang
  step: number
  pick: (step: number) => void
  touch: (event: PointerEvent) => void
}

// Schematic of a WeChat 4.x main window in the state the selected step leaves it in.
// Hidden from assistive technology: the step buttons outside it carry the same navigation.
function WeChatWindow({ lang, step, pick, touch }: WindowProps) {
  const s = walkthrough.scene[lang]
  const transcribed = step >= 2
  const replied = step >= 4

  // Corner brackets while one of `steps` is selected. With `goto`, a click in the region selects that step.
  const region = (steps: number[], goto?: number) => ({
    'data-on': steps.includes(step) || undefined,
    'data-goto': goto,
    onClick: goto === undefined ? undefined : () => pick(goto),
  })
  // The forward picker covers most of the window while it is open, so only its own number is drawn then.
  const pin = (n: number) =>
    step < 5 && (
      <span className="wx-pin" data-on={step === n || undefined}>
        {n}
      </span>
    )

  return (
    <div
      className="wx-window"
      aria-hidden="true"
      onPointerOver={event => {
        if ((event.target as Element).closest('[data-goto], .wx-pin')) touch(event)
      }}
    >
      <div className="wx-nav">
        <div className="wx-lights">
          <i />
          <i />
          <i />
        </div>
        <i className="wx-av" />
        <i className="wx-navicon is-on" />
        <i className="wx-navicon" />
        <i className="wx-navicon" />
        <i className="wx-navicon" />
      </div>

      <div className="wx-side">
        <div className="wx-search">
          <i />
        </div>
        <div className="wx-chatrow is-active">
          <i className="wx-av" />
          <b>{s.group}</b>
          <i className="wx-ghost" />
        </div>
        <div className="wx-chatrow wx-region" {...region([1], 1)}>
          <i className="wx-av" />
          <b>{s.finance}</b>
          <span className="wx-preview">{s.financePreview}</span>
          <span className="wx-badge">3</span>
          {pin(1)}
        </div>
        <div className="wx-chatrow wx-region" {...region([1])}>
          <i className="wx-av" />
          <b>{s.muted}</b>
          <i className="wx-ghost" />
          <span className="wx-badge is-dot" />
        </div>
        {[s.weekly, s.peer].map(name => (
          <div key={name} className="wx-chatrow">
            <i className="wx-av" />
            <b>{name}</b>
            <i className="wx-ghost" />
          </div>
        ))}
        <div className="wx-chatrow">
          <i className="wx-av" />
          <i className="wx-ghost is-name" />
          <i className="wx-ghost" />
        </div>
      </div>

      <div className="wx-chat">
        <div className="wx-header">
          <span>
            <span className="wx-region" {...region([1])}>
              {s.group}
            </span>{' '}
            <small>(8)</small>
          </span>
          <i className="wx-more" />
        </div>

        <div className="wx-msgs">
          <div className="wx-thread">
            {['', ' is-me', '', ' is-me'].map((side, index) => (
              <div key={index} className={`wx-row is-old${side}`}>
                <i className="wx-av" />
                <i className={`wx-bubble${side}`} />
              </div>
            ))}
            <span className="wx-time">10:42</span>
            <div className="wx-row">
              <i className="wx-av" />
              <div className="wx-stack wx-region" {...region([2], 2)}>
                <span className="wx-sender">{s.member}</span>
                <span className="wx-bubble wx-voice">
                  <VoiceGlyph />
                  {'12"'}
                  {!transcribed && <i className="wx-unplayed" />}
                </span>
                {transcribed && <span className="wx-bubble wx-transcript">{s.transcript}</span>}
                {pin(2)}
              </div>
            </div>
            <div className="wx-row">
              <i className="wx-av" />
              <div className="wx-stack wx-region" {...region([2, 3], 3)}>
                <span className="wx-sender">{s.member}</span>
                <FileCard name={s.file} size={s.fileSize} />
                {pin(3)}
              </div>
            </div>
            <div className="wx-row">
              <i className="wx-av" />
              <div className="wx-stack wx-region" {...region([2, 4])}>
                <span className="wx-sender">{s.member}</span>
                <span className="wx-bubble">{s.ask}</span>
              </div>
            </div>
            {replied && (
              <>
                <div className="wx-row is-me is-sent">
                  <i className="wx-av" />
                  <div className="wx-stack wx-region" {...region([4], 4)}>
                    <span className="wx-bubble is-me">{s.reply}</span>
                    <span className="wx-quote">
                      {s.member}: {s.ask}
                    </span>
                    {pin(4)}
                  </div>
                </div>
                {/* Sent by the reply, and the message the next step forwards: once the
                    picker is open the number sits on the picker instead. */}
                <div className="wx-row is-me is-sent">
                  <i className="wx-av" />
                  <div className="wx-stack wx-region" {...region([4, 5], 5)}>
                    <FileCard name={s.fixed} size={s.fixedSize} />
                    {step === 4 && pin(5)}
                  </div>
                </div>
              </>
            )}
          </div>
        </div>

        <div
          className="wx-composer"
          data-goto={replied ? undefined : 4}
          onClick={replied ? undefined : () => pick(4)}
        >
          <div className="wx-tools">
            <i />
            <i />
            <i />
          </div>
          <i className="wx-caret" />
          <i className="wx-sendkey" />
          {!replied && pin(4)}
        </div>
      </div>

      {step === 5 && (
        <div className="wx-picker">
          <div className="wx-picker-list">
            <i className="wx-ghost is-field" />
            {[s.weekly, s.peer, s.finance, s.muted].map((name, index) => (
              <div key={name} className="wx-pick">
                <i className="wx-check" data-on={index < 2 || undefined} />
                <span>{name}</span>
              </div>
            ))}
            <div className="wx-pick">
              <i className="wx-check" />
              <i className="wx-ghost" />
            </div>
          </div>
          <div className="wx-picker-side">
            <div className="wx-chosen wx-region" data-on>
              {[s.weekly, s.peer].map(name => (
                <div key={name} className="wx-pick">
                  <i className="wx-av" />
                  <span>{name}</span>
                </div>
              ))}
            </div>
            <div className="wx-pick wx-forwarded">
              <DocGlyph />
              <span>{s.fixed}</span>
            </div>
            <span className="wx-note">{s.note}</span>
            <div className="wx-actions">
              <span className="wx-key">{s.send}</span>
              <span className="wx-key wx-region" data-on>
                {s.cancel}
              </span>
            </div>
          </div>
          <span className="wx-pin" data-on>
            5
          </span>
        </div>
      )}
    </div>
  )
}

// How long each step stays up while the walkthrough plays by itself.
const STEP_MS = 4500

export function Walkthrough({ lang }: { lang: Lang }) {
  const [step, setStep] = useState(1)
  // The steps play in turn until the visitor touches one of them.
  const [playing, setPlaying] = useState(true)
  const figure = useRef<HTMLElement>(null)
  const cycle = useRef<number | undefined>(undefined)
  const dwell = useRef<number | undefined>(undefined)
  const { steps } = walkthrough

  useEffect(() => {
    if (!playing || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    let onScreen = false
    // The timer runs only while the figure is on screen in a visible tab. Coming back starts
    // a full interval, so the step never changes the moment the figure reappears.
    const sync = () => {
      window.clearInterval(cycle.current)
      if (onScreen && !document.hidden) {
        cycle.current = window.setInterval(
          () => setStep(current => (current % walkthrough.steps.length) + 1),
          STEP_MS,
        )
      }
    }
    const observer = new IntersectionObserver(
      entries => {
        onScreen = entries[entries.length - 1].isIntersecting
        sync()
      },
      { threshold: 0.4 },
    )
    observer.observe(figure.current!)
    document.addEventListener('visibilitychange', sync)
    return () => {
      window.clearInterval(cycle.current)
      observer.disconnect()
      document.removeEventListener('visibilitychange', sync)
    }
  }, [playing])

  // Ends the autoplay for good. The timer is cleared here and not left to the effect cleanup,
  // which runs after the next render: a tick due before then would still move the step.
  const stop = () => {
    window.clearInterval(cycle.current)
    setPlaying(false)
  }

  const pick = (next: number) => {
    window.clearTimeout(dwell.current)
    stop()
    setStep(next)
  }

  // A mouse over a step counts as touching it. A finger does not: one that starts a scroll
  // there fires pointer events too, so touch screens are left to the click.
  const touch = (event: PointerEvent) => {
    if (event.pointerType === 'mouse') stop()
  }

  // Hover selects only once the mouse rests on a row, so crossing the list on the way to the
  // code below it does not flip through the steps.
  const hover = (event: PointerEvent, next: number) => {
    if (event.pointerType !== 'mouse') return
    stop()
    window.clearTimeout(dwell.current)
    dwell.current = window.setTimeout(() => setStep(next), 120)
  }

  return (
    <section className="section" aria-labelledby="walkthrough-heading">
      <div className="container">
        <header className="section-head walk-head">
          <h2 id="walkthrough-heading">{walkthrough.title[lang]}</h2>
          <p>{walkthrough.lede[lang]}</p>
          <a href="#tools">
            {walkthrough.allTools[lang]}
            <ArrowRight />
          </a>
        </header>

        <div className="walk">
          <figure ref={figure} className="wx surface">
            <div className="wx-bar">
              <div className="wx-steps" role="group" aria-label={walkthrough.stepGroup[lang]} onFocus={stop}>
                {steps.map((item, index) => (
                  <button
                    key={item.tool}
                    type="button"
                    aria-pressed={step === index + 1}
                    aria-label={`0${index + 1} ${item.title[lang]}`}
                    onClick={() => pick(index + 1)}
                    onPointerEnter={touch}
                  >
                    0{index + 1}
                  </button>
                ))}
              </div>
              <span className="wx-now">{steps[step - 1].title[lang]}</span>
            </div>
            <div className="wx-canvas">
              <WeChatWindow lang={lang} step={step} pick={pick} touch={touch} />
            </div>
            {/* All five sit in one grid cell, so the caption keeps the tallest one's height
                and nothing below it moves between steps. The readouts do the same. */}
            <figcaption>
              {steps.map((item, index) => (
                <p key={item.tool} data-active={step === index + 1 || undefined}>
                  <Rich text={item.body[lang]} />
                </p>
              ))}
            </figcaption>
          </figure>

          <div className="walk-side">
            <ol className="steps" onFocus={stop}>
              {steps.map((item, index) => (
                <li key={item.tool} data-active={step === index + 1 || undefined}>
                  <h3>
                    <button
                      type="button"
                      aria-pressed={step === index + 1}
                      onClick={() => pick(index + 1)}
                      onPointerEnter={event => hover(event, index + 1)}
                      onPointerLeave={() => window.clearTimeout(dwell.current)}
                    >
                      <span className="step-index">0{index + 1}</span>
                      <span className="step-title">{item.title[lang]}</span>
                      <code>{item.tool}</code>
                    </button>
                  </h3>
                </li>
              ))}
            </ol>
            <div className="readouts">
              {steps.map((item, index) => (
                <div key={item.tool} className="readout" data-active={step === index + 1 || undefined}>
                  <CodeBlock label={walkthrough.call[lang]} kind="data" code={item.call[lang]} />
                  <CodeBlock label={walkthrough.returns[lang]} kind="data" code={item.returns[lang]} />
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
