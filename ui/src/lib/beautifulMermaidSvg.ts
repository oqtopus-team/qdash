/**
 * Post-processing for SVG from beautiful-mermaid, which is written to be a
 * standalone file rather than markup inlined next to other diagrams.
 */

/** Confines a stylesheet from a fast render to the diagram with `id`. */
function scopeCss(css: string, id: string): string {
  return (
    css
      // The page's own font replaces the web font the renderer would fetch.
      // Font URLs contain `;` (`wght@400;500`), so skip over url(...) and quoted strings.
      .replace(/@import\s+(?:url\([^)]*\)|"[^"]*"|'[^']*')[^;]*;/g, "")
      .replace(/font-family:\s*'Inter'[^;}]*/g, "font-family: inherit")
      .replace(/([^{}]+)\{/g, (_match, selectors: string) => {
        const scoped = selectors
          .split(",")
          .map((selector) => selector.trim())
          .map((selector) => (selector === "svg" ? `#${id}` : `#${id} ${selector}`))
          .join(", ");
        return `\n  ${scoped} {`;
      })
  );
}

/**
 * The fast renderer writes page-wide `<style>` rules and fixed marker ids,
 * which would leak between diagrams once inlined. Scope both to this
 * diagram, and size it like Mermaid does: full width up to its natural size.
 */
export function scopeBeautifulSvg(svg: string, id: string): string {
  // Only rewrite references to ids the diagram defines, and only in markup:
  // labels appear as text and in `data-*` attributes, and must stay as written.
  const tags = (markup: string, scopeTag: (tag: string) => string) =>
    markup.replace(/<[a-zA-Z][^>]*>/g, scopeTag);
  const defined = new Set<string>();
  tags(svg, (tag) => {
    const ref = /\sid="([^"]+)"/.exec(tag)?.[1];
    if (ref !== undefined) defined.add(ref);
    return tag;
  });
  const scopeRefs = (value: string) =>
    value.replace(/url\(#([^)]+)\)/g, (match, ref: string) =>
      defined.has(ref) ? `url(#${id}-${ref})` : match,
    );

  const scoped = tags(svg, (tag) =>
    tag.replace(
      /(\s)([\w:-]+)="([^"]*)"/g,
      (attribute, space: string, name: string, value: string) => {
        if (name === "id") return `${space}id="${id}-${value}"`;
        if (name.startsWith("data-")) return attribute;
        return `${space}${name}="${scopeRefs(value)}"`;
      },
    ),
  ).replace(
    /<style>([\s\S]*?)<\/style>/g,
    (_match, css: string) => `<style>${scopeCss(scopeRefs(css), id)}\n</style>`,
  );
  return scoped.replace(/^<svg\b[^>]*>/, (tag) => {
    const width = /\swidth="([\d.]+)"/.exec(tag)?.[1];
    let next = tag.replace(/\s(?:width|height)="[^"]*"/g, "");
    next = next.replace(/^<svg\b/, `<svg id="${id}" width="100%"`);
    if (width === undefined) return next;
    return /\sstyle="/.test(next)
      ? next.replace(/\sstyle="([^"]*)"/, ` style="$1;max-width:${width}px"`)
      : next.replace(/>$/, ` style="max-width:${width}px">`);
  });
}
