import { useState } from "react";

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { Drawer, DrawerContent, DrawerDescription, DrawerTitle } from "@/components/ui/Drawer";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(cleanup);

/** Opens the drawer from a plain button, not a Drawer.Trigger, like the tab bar's More. */
function Harness({ side }: { side?: "bottom" | "right" }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Open sheet
      </button>
      <Drawer open={open} onOpenChange={setOpen} direction={side}>
        <DrawerContent className="lg:hidden" side={side}>
          <DrawerTitle>Options</DrawerTitle>
          <DrawerDescription>Pick a destination</DrawerDescription>
          <button type="button" onClick={() => setOpen(false)}>
            Close sheet
          </button>
        </DrawerContent>
      </Drawer>
    </>
  );
}

function openSheet() {
  const opener = screen.getByRole("button", { name: "Open sheet" });
  act(() => opener.focus());
  fireEvent.click(opener);
  return { opener, sheet: screen.getByRole("dialog", { name: "Options" }) };
}

describe("Drawer", () => {
  it("renders nothing while closed", () => {
    render(<Harness />);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens a titled, described modal sheet on the bottom edge and moves focus into it", () => {
    render(<Harness />);
    const { sheet } = openSheet();

    expect(sheet).toHaveAttribute("aria-modal", "true");
    expect(sheet).toHaveAccessibleDescription("Pick a destination");
    expect(sheet.contains(document.activeElement)).toBe(true);
    for (const token of ["bottom-0", "inset-x-0", "lg:hidden"]) {
      expect(sheet.className).toContain(token);
    }
    for (const inset of ["bottom", "left", "right"]) {
      expect(sheet.className).toContain(`env(safe-area-inset-${inset})`);
    }
  });

  it("opens on the right edge without the drag bar when asked", () => {
    render(<Harness side="right" />);
    const { sheet } = openSheet();

    for (const token of ["right-0", "inset-y-0", "h-dvh"]) {
      expect(sheet.className).toContain(token);
    }
    expect(sheet.className).not.toContain("bottom-0");
    expect(sheet.querySelector(".rounded-full")).toBeNull();
  });

  it("closes on Escape and returns focus to the opener", async () => {
    render(<Harness />);
    const { opener, sheet } = openSheet();

    fireEvent.keyDown(sheet, { key: "Escape" });

    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });

  it("returns focus to the opener when closed from inside", async () => {
    render(<Harness />);
    const { opener } = openSheet();

    fireEvent.click(screen.getByRole("button", { name: "Close sheet" }));

    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });

  it("has no accessibility violations closed or open", async () => {
    render(<Harness />);
    await expectNoA11yViolations();
    const { sheet } = openSheet();
    await expectNoA11yViolations(sheet);
  });
});
