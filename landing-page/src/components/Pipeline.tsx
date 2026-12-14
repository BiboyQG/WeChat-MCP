import { useState } from 'react'
import type { Lang } from '../prefs'
import { pipeline } from '../content/site'
import { Rich } from './Rich'
import './Pipeline.css'

const sidebarChats = ['产品周会', 'Lin Wei', 'File Transfer', '妈妈']
// The row profile splits the message area into 16 vertical bands.
const bands = Array.from({ length: 16 }, (_, index) => index)

// Decorative wireframe of a WeChat 4.x main window. Region names match the
// fields of the layout detector's result; stage overlays are driven from CSS
// by the data-stage attribute on the surrounding figure.
function WeChatWindow() {
  return (
    <div className="wx-window" aria-hidden="true">
      <span className="wx-origin">origin (−1512, 208)</span>
      <span className="wx-size">880 × 640 pt @2x</span>
      <span className="wx-dim">60pt</span>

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
        <span className="wx-tag">nav_rail</span>
      </div>

      <div className="wx-side">
        <div className="wx-search">
          <i />
        </div>
        <div className="wx-list">
          {sidebarChats.map((name, index) => (
            <div key={name} className={index === 0 ? 'wx-chatrow is-active' : 'wx-chatrow'}>
              <i className="wx-av" />
              <span className="wx-name">
                <span className="wx-ocr">{name}</span>
              </span>
              <i className="wx-preview" />
            </div>
          ))}
          <span className="wx-tag">sidebar_list</span>
        </div>
      </div>

      <div className="wx-chat">
        <div className="wx-header">
          <span className="wx-ocr">产品周会 (12)</span>
          <span className="wx-tag">chat_header</span>
        </div>

        <div className="wx-msgs">
          <div className="wx-bands">
            {bands.map(index => (
              <i key={index} />
            ))}
          </div>
          <span className="wx-scroll">Δy</span>
          <span className="wx-tag">message_area</span>

          <span className="wx-time wx-ocr wx-skip">10:42</span>
          <div className="wx-row">
            <i className="wx-av" />
            <div className="wx-stack">
              <span className="wx-sender wx-ocr wx-skip">Lin Wei</span>
              <span className="wx-bubble" data-sender="OTHER">
                <span className="wx-ocr">周五评审改到下午 3 点</span>
              </span>
            </div>
          </div>
          <div className="wx-row is-me">
            <span className="wx-bubble" data-sender="ME">
              <span className="wx-ocr">OK，slides 今晚发群里</span>
            </span>
            <i className="wx-av" />
          </div>
          <div className="wx-row">
            <i className="wx-av" />
            <div className="wx-stack">
              <span className="wx-sender wx-ocr wx-skip">陈默</span>
              <span className="wx-bubble" data-sender="OTHER">
                <span className="wx-ocr">记得带 Q3 数据</span>
              </span>
            </div>
          </div>
        </div>

        <div className="wx-composer">
          <div className="wx-tools">
            <i />
            <i />
            <i />
          </div>
          <span className="wx-paste">NSPasteboard → ⌘V → Return</span>
          <span className="wx-tag">composer_area</span>
        </div>
      </div>
    </div>
  )
}

export function Pipeline({ lang }: { lang: Lang }) {
  const [stage, setStage] = useState(0)

  return (
    <section className="section" aria-labelledby="pipeline-heading">
      <div className="container">
        <header className="section-head">
          <h2 id="pipeline-heading">{pipeline.title[lang]}</h2>
          <p>{pipeline.lede[lang]}</p>
        </header>

        <div className="pipeline">
          <figure className="wx surface" data-stage={stage + 1}>
            <div className="wx-bar">
              <div className="segmented wx-steps" role="group" aria-label={pipeline.stageGroup[lang]}>
                {pipeline.stages.map((item, index) => (
                  <button
                    key={item.title.en}
                    type="button"
                    aria-pressed={index === stage}
                    aria-label={`0${index + 1} ${item.title[lang]}`}
                    onClick={() => setStage(index)}
                  >
                    0{index + 1}
                  </button>
                ))}
              </div>
              {/* All four are laid out on top of each other so the bar keeps one height
                  and the window below does not move between stages. */}
              <div className="wx-readouts">
                {pipeline.stages.map((item, index) => (
                  <div
                    key={item.title.en}
                    className="wx-readout tokens"
                    data-active={index === stage || undefined}
                  >
                    {item.readout.map(fact => (
                      <span key={fact}>{fact}</span>
                    ))}
                  </div>
                ))}
              </div>
            </div>
            <div className="wx-canvas">
              <WeChatWindow />
            </div>
            <figcaption>
              <Rich text={pipeline.caption[lang]} />
            </figcaption>
          </figure>

          <ol className="stages">
            {pipeline.stages.map((item, index) => (
              <li
                key={item.title.en}
                data-active={index === stage || undefined}
                onMouseEnter={() => setStage(index)}
              >
                <h3>
                  <button type="button" aria-pressed={index === stage} onClick={() => setStage(index)}>
                    <span className="stage-index">0{index + 1}</span>
                    {item.title[lang]}
                  </button>
                </h3>
                <div className="stage-api tokens">
                  {item.apis.map(api => (
                    <code key={api}>{api}</code>
                  ))}
                </div>
                <p>
                  <Rich text={item.body[lang]} />
                </p>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </section>
  )
}
