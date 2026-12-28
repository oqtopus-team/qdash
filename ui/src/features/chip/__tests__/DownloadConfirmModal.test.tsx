import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { DownloadConfirmModal } from "../DownloadConfirmModal";

afterEach(cleanup);

function renderModal(onOptionsChange = vi.fn()) {
  render(
    <DownloadConfirmModal
      isOpen
      selectedCount={2}
      options={{ figureImages: true, jsonFigures: false, rawData: false }}
      counts={{ figureImages: 4, jsonFigures: 0, rawData: 2 }}
      isSubmitting={false}
      onOptionsChange={onOptionsChange}
      onConfirm={vi.fn()}
      onClose={vi.fn()}
    />,
  );
  return onOptionsChange;
}

describe("DownloadConfirmModal options", () => {
  it("toggles an artifact type from anywhere on its row", () => {
    const onOptionsChange = renderModal();
    fireEvent.click(screen.getByText("Raw data"));
    expect(onOptionsChange).toHaveBeenCalledWith({
      figureImages: true,
      jsonFigures: false,
      rawData: true,
    });
  });

  it("names each checkbox by its row and keeps it a focusable native control", () => {
    renderModal();
    const figures = screen.getByRole("checkbox", { name: /Figure images/ });
    expect(figures).toBeChecked();
    figures.focus();
    expect(figures).toHaveFocus();
  });

  it("disables a type with nothing to download, so neither the row nor the box toggles it", () => {
    const onOptionsChange = renderModal();
    const json = screen.getByRole("checkbox", { name: /JSON figures/ });
    expect(json).toBeDisabled();
    fireEvent.click(screen.getByText("JSON figures"));
    expect(onOptionsChange).not.toHaveBeenCalled();
  });
});

describe("DownloadConfirmModal file lookup", () => {
  const props = {
    isOpen: true,
    selectedCount: 3,
    options: { figureImages: false, jsonFigures: false, rawData: true },
    isSubmitting: false,
    onOptionsChange: vi.fn(),
    onConfirm: vi.fn(),
    onClose: vi.fn(),
  };

  it("waits for the files, keeping every type selectable without a count", async () => {
    render(
      <DownloadConfirmModal
        {...props}
        counts={{ figureImages: 0, jsonFigures: 0, rawData: 1 }}
        pendingCount={2}
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent("Looking up files");
    expect(screen.getByRole("button", { name: "Download" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: /JSON figures/ })).toBeEnabled();
    expect(screen.getByRole("checkbox", { name: /Raw data/ })).toHaveAccessibleName("Raw data …");
    await expectNoA11yViolations();
  });

  it("names results left out, offers a retry, and still downloads the others", async () => {
    const onRetryFailed = vi.fn();
    render(
      <DownloadConfirmModal
        {...props}
        counts={{ figureImages: 0, jsonFigures: 0, rawData: 2 }}
        failedCount={1}
        onRetryFailed={onRetryFailed}
      />,
    );

    expect(screen.getByRole("alert")).toHaveTextContent("Files of 1 result could not be looked up");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetryFailed).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Download" })).toBeEnabled();
    await expectNoA11yViolations();
  });
});
