import { useEffect, useMemo, useRef } from 'react'
import { Marked } from 'marked'
import DOMPurify from 'dompurify'
import diagramURL from 'mermaid/dist/mermaid.min.js?url'
import type { Mermaid } from 'mermaid'

let library: Promise<Mermaid> | undefined
function diagrams() {
  return (library ??= new Promise<Mermaid>((resolve, reject) => {
    const script = document.createElement('script')
    script.src = diagramURL
    script.onload = () => {
      const m = (window as unknown as { mermaid: Mermaid }).mermaid
      m.initialize({
        startOnLoad: false,
        securityLevel: 'strict',
        htmlLabels: false,
        maxTextSize: 10000,
        suppressErrorRendering: true,
      })
      resolve(m)
    }
    script.onerror = reject
    document.head.append(script)
  }))
}
const marked = new Marked({ renderer: { html: () => '' } })
export function markdown(text: string) {
  return DOMPurify.sanitize(marked.parse(text, { async: false, breaks: true }), {
    ALLOWED_TAGS: [
      'p',
      'br',
      'blockquote',
      'strong',
      'em',
      'del',
      'ul',
      'ol',
      'li',
      'pre',
      'code',
      'h1',
      'h2',
      'h3',
      'h4',
      'h5',
      'h6',
      'table',
      'thead',
      'tbody',
      'tr',
      'th',
      'td',
      'hr',
      'a',
    ],
    ALLOWED_ATTR: ['href', 'class'],
    ALLOWED_URI_REGEXP: /^https?:\/\//i,
    ALLOW_DATA_ATTR: false,
  })
}
let sequence = 0
export function Markdown({ text }: { text: string }) {
  const root = useRef<HTMLDivElement>(null)
  const html = useMemo(() => markdown(text), [text])
  useEffect(() => {
    let cancelled = false
    root.current?.querySelectorAll('pre code').forEach(async (node) => {
      const source = node.textContent?.trim() ?? ''
      if (
        source.length > 10000 ||
        (!node.classList.contains('language-mermaid') &&
          !/^(flowchart|graph|sequenceDiagram|classDiagram|stateDiagram|erDiagram|gantt|pie|gitGraph|mindmap|timeline)\b/.test(
            source,
          ))
      )
        return
      try {
        const m = await diagrams()
        if (cancelled) return
        const { svg } = await m.render('diagram' + ++sequence, source)
        if (!cancelled)
          node.replaceChildren(
            DOMPurify.sanitize(svg, {
              RETURN_DOM_FRAGMENT: true,
              USE_PROFILES: { svg: true, svgFilters: true },
              FORBID_TAGS: ['foreignObject', 'image', 'a', 'style'],
              FORBID_ATTR: ['href', 'xlink:href'],
            }) ?? source,
          )
      } catch {
        if (!cancelled) console.warn('Diagram unavailable; showing source')
      }
    })
    return () => {
      cancelled = true
    }
  }, [html])
  return <div ref={root} className="markdown" dangerouslySetInnerHTML={{ __html: html }} />
}
