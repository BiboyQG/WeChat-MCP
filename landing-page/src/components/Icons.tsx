import type { ReactNode } from 'react'

function Stroke({ size, children }: { size: number; children: ReactNode }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {children}
    </svg>
  )
}

export function BrandMark() {
  return (
    <svg width="22" height="22" viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="7" fill="#07C160" />
      <path
        fill="#fff"
        d="M13 7.5c-4.14 0-7.5 2.8-7.5 6.25 0 1.96 1.08 3.7 2.78 4.85L7.5 21.5l3.2-1.62c.73.2 1.5.3 2.3.3 4.14 0 7.5-2.8 7.5-6.25S17.14 7.5 13 7.5Z"
      />
      <path
        fill="#fff"
        stroke="#07C160"
        strokeWidth="1.5"
        strokeLinejoin="round"
        d="M20.25 13.25c3.45 0 6.25 2.3 6.25 5.15 0 1.6-.88 3.02-2.26 3.97l.51 2.38-2.6-1.3c-.6.16-1.24.25-1.9.25-3.45 0-6.25-2.3-6.25-5.15s2.8-5.3 6.25-5.3Z"
      />
    </svg>
  )
}

export function GitHubIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
      <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z" />
    </svg>
  )
}

export function CopyIcon() {
  return (
    <Stroke size={14}>
      <rect x="5.75" y="5.75" width="8" height="8" rx="1.5" />
      <path d="M10.25 5.75V3.5a1.25 1.25 0 0 0-1.25-1.25H3.5A1.25 1.25 0 0 0 2.25 3.5V9a1.25 1.25 0 0 0 1.25 1.25h2.25" />
    </Stroke>
  )
}

export function CheckIcon({ size = 14 }: { size?: number }) {
  return (
    <Stroke size={size}>
      <path d="m3 8.5 3.25 3.25L13 4.75" />
    </Stroke>
  )
}

export function ArrowUpRight() {
  return (
    <Stroke size={12}>
      <path d="M4.5 11.5 11.5 4.5M5.5 4.5h6v6" />
    </Stroke>
  )
}

export function ArrowRight() {
  return (
    <Stroke size={14}>
      <path d="M2.75 8h10.5M9.25 4l4 4-4 4" />
    </Stroke>
  )
}

export function ChevronDown() {
  return (
    <Stroke size={14}>
      <path d="m4 6.25 4 4 4-4" />
    </Stroke>
  )
}

export function PlusIcon() {
  return (
    <Stroke size={14}>
      <path d="M8 3v10M3 8h10" />
    </Stroke>
  )
}

export function SunIcon() {
  return (
    <Stroke size={14}>
      <circle cx="8" cy="8" r="2.75" />
      <path d="M8 1.5v1.25M8 13.25v1.25M1.5 8h1.25M13.25 8h1.25M3.4 3.4l.9.9M11.7 11.7l.9.9M3.4 12.6l.9-.9M11.7 4.3l.9-.9" />
    </Stroke>
  )
}

export function MoonIcon() {
  return (
    <Stroke size={14}>
      <path d="M13.25 9.4A5.5 5.5 0 0 1 6.6 2.75a5.5 5.5 0 1 0 6.65 6.65Z" />
    </Stroke>
  )
}
