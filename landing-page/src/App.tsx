import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { initialLang, initialTheme, savePref } from './prefs'
import type { Lang, Theme } from './prefs'
import { VERSION, hero, links, nav, pageTitle, specs } from './content/site'
import { Changelog } from './components/Changelog'
import { Faq } from './components/Faq'
import { ArrowRight, ArrowUpRight, BrandMark, GitHubIcon, MoonIcon, SunIcon } from './components/Icons'
import { Requirements } from './components/Requirements'
import { Rich } from './components/Rich'
import { SetupWorkbench } from './components/SetupWorkbench'
import { ToolSpec } from './components/ToolSpec'
import { Walkthrough } from './components/Walkthrough'
import './App.css'

type View = 'overview' | 'changelog'

const viewFromHash = (): View => (window.location.hash === '#changelog' ? 'changelog' : 'overview')

function App() {
  const [lang, setLang] = useState<Lang>(initialLang)
  const [theme, setTheme] = useState<Theme>(initialTheme)
  const [view, setView] = useState<View>(viewFromHash)
  const main = useRef<HTMLElement>(null)

  useEffect(() => {
    const onHashChange = () => {
      // Render the new view first: the link that was clicked may have been unmounted with the
      // old one, which would leave keyboard focus on <body>.
      flushSync(() => setView(viewFromHash()))
      window.scrollTo(0, 0)
      main.current?.focus({ preventScroll: true })
    }
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [])

  // Before paint: the :lang(zh) type rules depend on it.
  useLayoutEffect(() => {
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en'
    document.title = view === 'changelog' ? `WeChat MCP ${nav.changelog[lang]}` : pageTitle[lang]
  }, [lang, view])

  const chooseLang = (next: Lang) => {
    setLang(next)
    savePref('lang', next)
  }

  // A link to the view already in the URL fires no hashchange, so it would not scroll.
  const toTop = () => window.scrollTo(0, 0)

  const chooseTheme = (next: Theme) => {
    setTheme(next)
    document.documentElement.dataset.theme = next
    savePref('theme', next)
  }

  return (
    <>
      <header className="nav">
        <div className="container nav-inner">
          <a className="brand" href="#overview" onClick={toTop}>
            <BrandMark />
            <span className="brand-name">WeChat MCP</span>
            <span className="version-pill">
              <span className="version-dot" aria-hidden="true" />v{VERSION}
            </span>
          </a>

          <nav className="nav-views" aria-label={nav.views[lang]}>
            <a href="#overview" aria-current={view === 'overview' ? 'page' : undefined} onClick={toTop}>
              {nav.overview[lang]}
            </a>
            <a href="#changelog" aria-current={view === 'changelog' ? 'page' : undefined} onClick={toTop}>
              {nav.changelog[lang]}
            </a>
          </nav>

          <div className="nav-controls">
            <div className="segmented" role="group" aria-label={nav.language[lang]}>
              <button type="button" lang="en" aria-pressed={lang === 'en'} onClick={() => chooseLang('en')}>
                EN
              </button>
              <button type="button" lang="zh-CN" aria-pressed={lang === 'zh'} onClick={() => chooseLang('zh')}>
                中文
              </button>
            </div>
            <div className="segmented segmented-theme" role="group" aria-label={nav.theme[lang]}>
              <button type="button" aria-pressed={theme === 'light'} onClick={() => chooseTheme('light')}>
                <SunIcon />
                <span>{nav.light[lang]}</span>
              </button>
              <button type="button" aria-pressed={theme === 'dark'} onClick={() => chooseTheme('dark')}>
                <MoonIcon />
                <span>{nav.dark[lang]}</span>
              </button>
            </div>
          </div>

          <div className="nav-links">
            <a href={links.github} target="_blank" rel="noreferrer">
              <GitHubIcon />
              <span>GitHub</span>
            </a>
            <a href={links.pypi} target="_blank" rel="noreferrer">
              PyPI
              <ArrowUpRight />
            </a>
          </div>
        </div>
      </header>

      <main ref={main} tabIndex={-1}>
        {view === 'overview' && (
          <>
            <section className="hero">
              <div className="container">
                <div className="hero-grid">
                  <div className="hero-copy">
                    <a className="hero-release" href="#changelog">
                      <span className="version-dot" aria-hidden="true" />v{VERSION}
                      <span className="hero-release-sep" aria-hidden="true">
                        /
                      </span>
                      {hero.release[lang]}
                      <ArrowRight />
                    </a>
                    <h1>
                      <span>{hero.problem[lang]}</span> <span>{hero.answer[lang]}</span>
                    </h1>
                    <p className="hero-summary">
                      <Rich text={hero.summary[lang]} />
                    </p>
                    <p className="hero-summary">
                      <Rich text={hero.scope[lang]} />
                    </p>
                  </div>
                  <SetupWorkbench lang={lang} />
                </div>

                <dl className="specs">
                  {specs.map(spec => (
                    <div key={spec.term.en}>
                      <dt className="label">{spec.term[lang]}</dt>
                      <dd>
                        <Rich text={spec.value[lang]} />
                        {spec.detail && <small>{spec.detail[lang]}</small>}
                      </dd>
                    </div>
                  ))}
                </dl>
              </div>
            </section>

            <Walkthrough lang={lang} />
            <ToolSpec lang={lang} />
            <Requirements lang={lang} />
            <Faq lang={lang} />
          </>
        )}
        {view === 'changelog' && <Changelog lang={lang} />}
      </main>

      <footer className="footer">
        <div className="container footer-inner">
          <p>{nav.footer[lang]}</p>
          <nav className="footer-links" aria-label={nav.project[lang]}>
            <a href={links.github} target="_blank" rel="noreferrer">
              GitHub
            </a>
            <a href={links.pypi} target="_blank" rel="noreferrer">
              PyPI
            </a>
            <a href={links.guide} target="_blank" rel="noreferrer">
              {nav.guide[lang]}
            </a>
            <a href={links.issues} target="_blank" rel="noreferrer">
              {nav.issues[lang]}
            </a>
          </nav>
        </div>
      </footer>
    </>
  )
}

export default App
