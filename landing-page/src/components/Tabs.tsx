import type { KeyboardEvent, ReactNode } from 'react'

type TabsProps<T extends string> = {
  // Prefix for tab ids; the matching panel must use id `${idBase}-panel`.
  idBase: string
  label: string
  items: { id: T; label: ReactNode }[]
  value: T
  onChange: (id: T) => void
  vertical?: boolean
  className?: string
}

export function Tabs<T extends string>({
  idBase,
  label,
  items,
  value,
  onChange,
  vertical = false,
  className,
}: TabsProps<T>) {
  const onKeyDown = (event: KeyboardEvent, index: number) => {
    // A vertical list is laid out as a row on narrow screens, so it answers to both axes.
    const prevKeys = vertical ? ['ArrowUp', 'ArrowLeft'] : ['ArrowLeft']
    const nextKeys = vertical ? ['ArrowDown', 'ArrowRight'] : ['ArrowRight']
    const last = items.length - 1
    let target: number
    if (nextKeys.includes(event.key)) target = index === last ? 0 : index + 1
    else if (prevKeys.includes(event.key)) target = index === 0 ? last : index - 1
    else if (event.key === 'Home') target = 0
    else if (event.key === 'End') target = last
    else return
    event.preventDefault()
    onChange(items[target].id)
    document.getElementById(`${idBase}-tab-${items[target].id}`)?.focus()
  }

  return (
    <div
      role="tablist"
      aria-label={label}
      aria-orientation={vertical ? 'vertical' : 'horizontal'}
      className={className}
    >
      {items.map((item, index) => (
        <button
          key={item.id}
          type="button"
          role="tab"
          id={`${idBase}-tab-${item.id}`}
          aria-selected={item.id === value}
          aria-controls={`${idBase}-panel`}
          tabIndex={item.id === value ? 0 : -1}
          onClick={() => onChange(item.id)}
          onKeyDown={event => onKeyDown(event, index)}
        >
          {item.label}
        </button>
      ))}
    </div>
  )
}
