// Copy strings mark identifiers with backticks; odd segments become <code>.
export function Rich({ text }: { text: string }) {
  return text.split('`').map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part))
}
