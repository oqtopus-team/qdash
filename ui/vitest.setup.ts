import "@testing-library/jest-dom/vitest";
import { HotkeyManager } from "@tanstack/react-hotkeys";
import { MotionGlobalConfig } from "motion/react";
import { afterEach } from "vite-plus/test";

// Motion animations jump to their end state: tests assert final styles synchronously, and
// happy-dom's Web Animations stub rejects the finish promise of an animation Motion cancels.
MotionGlobalConfig.skipAnimations = true;

// Browser stubs apply only to tests that run in the happy-dom environment.
if (typeof window !== "undefined") {
  // Nothing is laid out, so no element has a box; happy-dom would report one for every
  // element. A test that needs an element to count as visible stubs its getClientRects.
  Element.prototype.getClientRects = (): DOMRectList =>
    Object.assign([] as DOMRect[], { item: () => null });
  // happy-dom has no window.alert; give tests a no-op one to spy on.
  window.alert = () => undefined;

  // happy-dom leaves document.compatMode undefined, which KaTeX treats as quirks mode: it
  // warns on import. The app is served with <!doctype html>, i.e. standards mode.
  // Patch the instance: happy-dom's document is not an instance of the global Document.
  Object.defineProperty(document, "compatMode", { configurable: true, value: "CSS1Compat" });

  // Chromium creates <selectedcontent> as HTMLSelectedContentElement; happy-dom does not
  // know the tag and returns an HTMLUnknownElement, so React warns that it is unrecognized.
  const createElement = document.createElement.bind(document);
  document.createElement = ((tagName: string, options?: ElementCreationOptions) => {
    const element = createElement(tagName, options);
    if (tagName.toLowerCase() === "selectedcontent") {
      Object.defineProperty(element, Symbol.toStringTag, { value: "HTMLSelectedContentElement" });
    }
    return element;
  }) as typeof document.createElement;

  // happy-dom binds each Storage method onto the instance on first use, so a spy on
  // Storage.prototype, as a browser test would set it, is never reached. Route the
  // instance's methods through the prototype on every call. They stay configurable, so
  // Object.keys(storage) can still list only the stored keys.
  const method = (value: (...args: never[]) => unknown) => ({ value, configurable: true });
  for (const storage of [window.localStorage, window.sessionStorage]) {
    Object.defineProperties(storage, {
      getItem: method((key: string) => Storage.prototype.getItem.call(storage, key)),
      setItem: method((key: string, value: string) =>
        Storage.prototype.setItem.call(storage, key, value),
      ),
      removeItem: method((key: string) => Storage.prototype.removeItem.call(storage, key)),
      clear: method(() => Storage.prototype.clear.call(storage)),
      key: method((index: number) => Storage.prototype.key.call(storage, index)),
    });
  }

  class ResizeObserverMock implements ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }

  globalThis.ResizeObserver = ResizeObserverMock;

  // vaul injects keyframe animations for its drawer and backdrop. Radix keeps a closing
  // dialog mounted until its exit animation ends, and happy-dom never fires animationend,
  // so a closed drawer would stay in the DOM. Close drawers at once, as with Motion above.
  // happy-dom resolves this cascade by specificity alone, so the selectors outrank vaul's.
  const noDrawerAnimation = document.createElement("style");
  noDrawerAnimation.textContent =
    "[data-vaul-drawer][data-vaul-snap-points][data-vaul-drawer-direction][data-state][data-vaul-animate]," +
    "[data-vaul-overlay][data-vaul-snap-points][data-state][data-vaul-animate]" +
    "{animation-name:none!important}";
  document.head.append(noDrawerAnimation);
  HTMLElement.prototype.scrollIntoView = () => undefined;

  // happy-dom derives navigator.platform from the host ("X11; Darwin arm64" reads as Windows to
  // TanStack Hotkeys), so pin it: `Mod` is Control and labels read "Ctrl" on every machine.
  Object.defineProperty(window.navigator, "platform", {
    configurable: true,
    get: () => "Linux x86_64",
  });
  // Registrations unmount with each test, but a sequence in progress or an activated scope
  // lives on the hotkey manager singleton; start every test from a fresh one.
  afterEach(() => {
    HotkeyManager.resetInstance();
  });

  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: (query: string): MediaQueryList => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
}
