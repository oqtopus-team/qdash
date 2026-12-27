// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { rewriteDemoLinks } from "./demoLinks";

vi.mock("@/lib/demo/demoMode", () => ({ IS_DEMO_MODE: true }));

function pressed(href: string): string | null {
  const link = document.createElement("a");
  link.setAttribute("href", href);
  const label = document.createElement("span");
  link.append(label);
  document.body.append(link);
  label.dispatchEvent(new Event("pointerdown", { bubbles: true }));
  return link.getAttribute("href");
}

describe("rewriteDemoLinks", () => {
  let stop: () => void;

  beforeEach(() => {
    stop = rewriteDemoLinks();
  });

  afterEach(() => {
    stop();
    document.body.replaceChildren();
  });

  it("points a plain app link at its hash route", () => {
    expect(pressed("/task-results/t1?tab=log")).toBe("#/task-results/t1?tab=log");
  });

  it.each([
    "/qdash/demo/#/chip",
    "//example.com/x",
    "https://example.com/x",
    "./demo-data/files/a.png",
    "#section",
  ])("leaves %s alone", (href) => {
    expect(pressed(href)).toBe(href);
  });
});
