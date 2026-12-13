/**
 * Click-to-zoom for <Diagram /> figures (src/components/Diagram.astro).
 *
 * One delegated listener on `document` survives ClientRouter page swaps, so the
 * module needs no per-page setup. The dialog is created lazily and re-created
 * when a swap has removed it from the body.
 */

const LIGHTBOX_ID_SUFFIX = "-lb";

let dialog: HTMLDialogElement | null = null;
let returnFocus: HTMLElement | null = null;

function closeDialog(): void {
  if (dialog?.open) dialog.close();
}

function getDialog(): HTMLDialogElement {
  if (dialog?.isConnected) return dialog;

  const element = document.createElement("dialog");
  element.className = "qd-diagram-dialog";
  element.innerHTML = `
    <div class="qd-diagram-dialog-panel">
      <button type="button" class="qd-diagram-dialog-close" aria-label="Close diagram">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <line x1="18" y1="6" x2="6" y2="18"></line>
          <line x1="6" y1="6" x2="18" y2="18"></line>
        </svg>
      </button>
      <div class="qd-diagram-dialog-body"></div>
      <p class="qd-diagram-dialog-caption"></p>
    </div>
  `;

  element.querySelector(".qd-diagram-dialog-close")?.addEventListener("click", closeDialog);
  // A click on the backdrop targets the <dialog> itself; clicks on the panel do not.
  element.addEventListener("click", (event) => {
    if (event.target === element) closeDialog();
  });
  element.addEventListener("close", () => {
    // Drop the clone so its rewritten IDs leave the DOM with it.
    element.querySelector(".qd-diagram-dialog-body")?.replaceChildren();
    document.documentElement.style.removeProperty("overflow");
    returnFocus?.focus({ preventScroll: true });
    returnFocus = null;
  });

  document.body.appendChild(element);
  dialog = element;
  return element;
}

/** Suffixes every ID in the clone and the references to it, so no ID repeats on the page. */
function renameIds(svg: SVGSVGElement): void {
  const renamed = new Map<string, string>();
  for (const element of svg.querySelectorAll("[id]")) {
    const next = `${element.id}${LIGHTBOX_ID_SUFFIX}`;
    renamed.set(element.id, next);
    element.id = next;
  }
  if (renamed.size === 0) return;

  for (const element of [svg, ...svg.querySelectorAll("*")]) {
    for (const attribute of [...element.attributes]) {
      let value = attribute.value.replace(/url\(#([^)]+)\)/g, (match, id: string) => {
        const next = renamed.get(id);
        return next ? `url(#${next})` : match;
      });
      const isHref = attribute.name === "href" || attribute.name === "xlink:href";
      const target = isHref && value.startsWith("#") ? renamed.get(value.slice(1)) : undefined;
      if (target) value = `#${target}`;
      if (value !== attribute.value) element.setAttribute(attribute.name, value);
    }
  }
}

function openDiagram(figure: HTMLElement, trigger: HTMLElement): void {
  const source = figure.querySelector<SVGSVGElement>(".qd-diagram-scroll > svg");
  if (!source) return;

  const lightbox = getDialog();
  const clone = source.cloneNode(true) as SVGSVGElement;
  renameIds(clone);

  const caption = figure.querySelector("figcaption")?.textContent?.trim() ?? "";
  const label = caption || source.getAttribute("aria-label") || "Diagram";
  lightbox.setAttribute("aria-label", label);

  const panel = lightbox.querySelector<HTMLElement>(".qd-diagram-dialog-panel");
  const minWidth = figure.style.getPropertyValue("--qd-diagram-min-width");
  if (panel && minWidth) panel.style.setProperty("--qd-diagram-min-width", minWidth);

  lightbox.querySelector(".qd-diagram-dialog-body")?.replaceChildren(clone);
  const captionElement = lightbox.querySelector<HTMLElement>(".qd-diagram-dialog-caption");
  if (captionElement) {
    captionElement.textContent = caption;
    captionElement.hidden = caption === "";
  }

  returnFocus = trigger;
  document.documentElement.style.overflow = "hidden";
  lightbox.showModal();
}

function onClick(event: MouseEvent): void {
  if (event.defaultPrevented || event.button !== 0) return;
  const target = event.target;
  if (!(target instanceof Element)) return;

  const trigger = target.closest<HTMLElement>(".qd-diagram-expand, .qd-diagram-scroll");
  const figure = trigger?.closest<HTMLElement>(".qd-diagram");
  if (!trigger || !figure) return;

  // Return focus to the figure's button even when the SVG itself was clicked.
  const button = figure.querySelector<HTMLElement>(".qd-diagram-expand") ?? trigger;
  openDiagram(figure, button);
}

declare global {
  interface Window {
    __qdDiagramLightbox?: boolean;
  }
}

if (!window.__qdDiagramLightbox) {
  window.__qdDiagramLightbox = true;
  document.addEventListener("click", onClick);
}

// A module, not a global script: its top-level names stay out of the shared scope.
export {};
