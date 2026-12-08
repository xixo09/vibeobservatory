import { projectColor, projectMonogram, projectName } from '../project'

export function ProjectMonogram({ name }: { name: string }) {
  const text = projectMonogram(name)
  const color = projectColor(name)
  return (
    <svg className="pmono" viewBox="0 0 16 16" aria-hidden="true"
      style={{ color, backgroundColor: `color-mix(in srgb, ${color} 14%, transparent)` }}>
      <text x="8" y="10.8" textAnchor="middle" fill="currentColor" fontSize="8.25" fontWeight="700"
        textLength={Array.from(text).length === 1 ? 6 : 12} lengthAdjust="spacingAndGlyphs">{text}</text>
    </svg>
  )
}

export function ProjectHeader({ name, count, className = '' }: { name: string; count?: number; className?: string }) {
  name = projectName(name)
  return (
    <div className={`phead ${className}`} title={name}>
      <ProjectMonogram name={name} />
      <span className="pname">{name}</span>
      {count != null && count > 1 && <span className="pcount">{count}</span>}
    </div>
  )
}
