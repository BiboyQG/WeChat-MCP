import { useState } from 'react'
import type { Lang } from '../prefs'
import { faq } from '../content/site'
import { PlusIcon } from './Icons'
import { Rich } from './Rich'
import './Faq.css'

function FaqItem({ id, question, answer }: { id: string; question: string; answer: string }) {
  const [open, setOpen] = useState(false)

  return (
    <div className="faq-item" data-open={open || undefined}>
      <h3>
        <button
          type="button"
          id={`${id}-button`}
          aria-expanded={open}
          aria-controls={`${id}-panel`}
          onClick={() => setOpen(value => !value)}
        >
          <span>{question}</span>
          <PlusIcon />
        </button>
      </h3>
      {/* inert keeps the collapsed answer out of the tab order and the accessibility tree
          while it stays in the DOM for the height transition. */}
      <div id={`${id}-panel`} role="region" aria-labelledby={`${id}-button`} className="faq-panel" inert={!open}>
        <div>
          <p>
            <Rich text={answer} />
          </p>
        </div>
      </div>
    </div>
  )
}

export function Faq({ lang }: { lang: Lang }) {
  return (
    <section className="section" aria-labelledby="faq-heading">
      <div className="container faq">
        <h2 id="faq-heading">{faq.title[lang]}</h2>
        <div>
          {faq.items.map((item, index) => (
            <FaqItem key={item.q.en} id={`faq-${index}`} question={item.q[lang]} answer={item.a[lang]} />
          ))}
        </div>
      </div>
    </section>
  )
}
