import { cleanup, render, screen } from "@testing-library/react";
import { Settings } from "lucide-react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { expectNoA11yViolations, findBlockingA11yViolations } from "@/test/a11y";

describe("accessibility of shared primitives", () => {
  afterEach(() => cleanup());

  it("reports a serious violation such as an unnamed icon-only button", async () => {
    render(
      <button type="button">
        <Settings aria-hidden="true" />
      </button>,
    );

    const violations = await findBlockingA11yViolations();

    expect(violations.map((violation) => violation.id)).toContain("button-name");
  });

  it("still checks the content of an open modal Dialog", async () => {
    render(
      <Dialog open>
        <DialogContent>
          <DialogTitle>Rename flow</DialogTitle>
          <DialogDescription>Choose a new name for this flow.</DialogDescription>
          <button type="button">
            <Settings aria-hidden="true" />
          </button>
        </DialogContent>
      </Dialog>,
    );

    const violations = await findBlockingA11yViolations();

    expect(violations.map((violation) => violation.id)).toContain("button-name");
  });

  it("names an open Dialog by its title and description", async () => {
    render(
      <Dialog open>
        <DialogContent>
          <DialogTitle>Rename flow</DialogTitle>
          <DialogDescription>Choose a new name for this flow.</DialogDescription>
          <label>
            Flow name
            <input defaultValue="rabi" />
          </label>
        </DialogContent>
      </Dialog>,
    );

    const dialog = screen.getByRole("dialog", { name: "Rename flow" });
    expect(dialog).toHaveAccessibleDescription("Choose a new name for this flow.");
    await expectNoA11yViolations();
  });

  it("keeps an open ConfirmDialog free of violations, including while pending", async () => {
    const { rerender } = render(
      <ConfirmDialog
        open
        title="Delete flow"
        description="This flow will be removed permanently."
        confirmLabel="Delete"
        destructive
        onConfirm={() => undefined}
        onOpenChange={() => undefined}
      />,
    );

    const dialog = screen.getByRole("dialog", { name: "Delete flow" });
    expect(dialog).toHaveAccessibleDescription("This flow will be removed permanently.");
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument();
    await expectNoA11yViolations();

    rerender(
      <ConfirmDialog
        open
        pending
        title="Delete flow"
        description="This flow will be removed permanently."
        confirmLabel="Delete"
        destructive
        onConfirm={() => undefined}
        onOpenChange={() => undefined}
      />,
    );
    expect(screen.getByRole("button", { name: "Delete" })).toBeDisabled();
    await expectNoA11yViolations();
  });

  it("keeps an open DropdownMenu with items, a label, and checkbox items free of violations", async () => {
    render(
      <DropdownMenu open>
        <DropdownMenuTrigger aria-label="Flow actions" className="btn btn-ghost btn-square">
          <Settings aria-hidden="true" />
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuLabel>Columns</DropdownMenuLabel>
          <DropdownMenuCheckboxItem checked>Status</DropdownMenuCheckboxItem>
          <DropdownMenuCheckboxItem checked={false}>Duration</DropdownMenuCheckboxItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem>View execution</DropdownMenuItem>
          <DropdownMenuItem disabled>Archive</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    // The open menu hides everything outside it, trigger included, from assistive technology.
    expect(screen.getByRole("button", { name: "Flow actions", hidden: true })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByRole("menuitemcheckbox", { name: "Status" })).toBeChecked();
    await expectNoA11yViolations();
  });

  it("describes an icon-only Tooltip trigger with the open tooltip", async () => {
    render(
      <Tooltip open>
        <TooltipTrigger asChild>
          <button type="button" aria-label="Settings" className="btn btn-ghost btn-square">
            <Settings aria-hidden="true" />
          </button>
        </TooltipTrigger>
        <TooltipContent>Open workspace settings</TooltipContent>
      </Tooltip>,
    );

    expect(screen.getByRole("button", { name: "Settings" })).toHaveAccessibleDescription(
      "Open workspace settings",
    );
    await expectNoA11yViolations();
  });
});
