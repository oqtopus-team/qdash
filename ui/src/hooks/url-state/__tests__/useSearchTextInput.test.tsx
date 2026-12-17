import { act, fireEvent, renderHook, screen, waitFor } from "@testing-library/react";
import type { ChangeEvent } from "react";
import { describe, expect, it, vi } from "vite-plus/test";

import { renderAtRoute } from "@/test/router";

import {
  NEW_FLOW_SEARCH_DEFAULTS,
  newFlowSearchSchema,
  useNewFlowUrlState,
} from "../useNewFlowUrlState";
import { useSearchTextInput } from "../useSearchTextInput";

function typed(value: string) {
  return { target: { value } } as ChangeEvent<HTMLInputElement>;
}

function setup(initial: string) {
  const write = vi.fn();
  const hook = renderHook(({ value }) => useSearchTextInput(value, write), {
    initialProps: { value: initial },
  });
  const type = (value: string) => act(() => hook.result.current.onChange(typed(value)));
  const urlReads = (value: string) => hook.rerender({ value });
  return { write, type, urlReads, shown: () => hook.result.current.value };
}

describe("useSearchTextInput", () => {
  it("shows what was typed until the URL reads it back", () => {
    const { write, type, urlReads, shown } = setup("");
    type("4");
    type("42");
    expect(write.mock.calls).toEqual([["4"], ["42"]]);
    expect(shown()).toBe("42");

    // The URL catches up one write at a time; the input keeps the latest keystroke.
    urlReads("4");
    expect(shown()).toBe("42");
    urlReads("42");
    expect(shown()).toBe("42");
  });

  it("shows a URL value it did not write at once", () => {
    const { type, urlReads, shown } = setup("chip-a");
    type("");
    expect(shown()).toBe("");
    // The page fills in a default chip for an empty field.
    urlReads("chip-b");
    expect(shown()).toBe("chip-b");
    urlReads("chip-c");
    expect(shown()).toBe("chip-c");
  });

  it("follows the URL when nothing was typed", () => {
    const { urlReads, shown } = setup("0");
    urlReads("1");
    expect(shown()).toBe("1");
  });

  it("lets go of typing that came back to the URL's value", () => {
    const { type, urlReads, shown } = setup("0");
    type("1");
    type("0");
    expect(shown()).toBe("0");

    // The router applies only the latest write, so the URL never shows "1".
    urlReads("0");
    expect(shown()).toBe("0");
    // A later change from outside, such as Back, is not mistaken for the earlier write.
    urlReads("1");
    expect(shown()).toBe("1");
    urlReads("1");
    expect(shown()).toBe("1");
  });

  it("lets go once the URL shows the last write, even one typed twice", () => {
    const { type, urlReads, shown } = setup("");
    type("1");
    type("12");
    type("1");
    urlReads("1");
    expect(shown()).toBe("1");
    // Forward to an entry that holds the earlier "12" shows it, not the finished typing.
    urlReads("12");
    expect(shown()).toBe("12");
  });
});

function ChipField() {
  const { chipId, setChipId } = useNewFlowUrlState();
  return <input aria-label="Chip ID" {...useSearchTextInput(chipId, setChipId)} />;
}

describe("useSearchTextInput on a route", () => {
  it("shows the URL's value after Back, even one typed before", async () => {
    const { goTo, back, urlUpdates } = await renderAtRoute(<ChipField />, {
      url: "/workflow/new?chip_id=1",
      path: "/workflow/new",
      validateSearch: newFlowSearchSchema,
      searchDefaults: NEW_FLOW_SEARCH_DEFAULTS,
    });
    await goTo("/workflow/new?chip_id=0");
    const input = screen.getByRole("textbox", { name: "Chip ID" });
    expect(input).toHaveValue("0");

    fireEvent.change(input, { target: { value: "1" } });
    fireEvent.change(input, { target: { value: "0" } });
    await waitFor(() =>
      expect(urlUpdates[urlUpdates.length - 1]).toEqual({
        searchStr: "?chip_id=0",
        history: "replace",
      }),
    );
    expect(input).toHaveValue("0");

    await back();
    expect(input).toHaveValue("1");
  });
});
