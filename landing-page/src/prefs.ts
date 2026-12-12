export type Lang = 'en' | 'zh'
export type Theme = 'light' | 'dark'
export type L10n = Record<Lang, string>

// localStorage throws SecurityError when the browser blocks site data
// (Safari with "Block all cookies"), which would otherwise blank the page.
function read(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export function savePref(key: 'lang' | 'theme', value: string) {
  try {
    localStorage.setItem(key, value)
  } catch {
    // The choice still applies for this visit; it just is not remembered.
  }
}

export function initialLang(): Lang {
  const saved = read('lang')
  if (saved === 'en' || saved === 'zh') return saved
  return navigator.language.toLowerCase().startsWith('zh') ? 'zh' : 'en'
}

// index.html resolves the theme before first paint and stores it on <html>.
export function initialTheme(): Theme {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'
}
