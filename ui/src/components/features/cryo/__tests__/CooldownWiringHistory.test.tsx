import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CooldownWiringHistory } from "@/components/features/cryo/CooldownWiringHistory";
import type { CooldownWiringEventResponse } from "@/schemas";

const snapshot = vi.hoisted(() => ({ value: "" }));

vi.mock("@/client/cooldown-wiring/cooldown-wiring", () => ({
  getListCooldownWiringEventsQueryKey: (id: string) => ["wiring", id],
  useCreateCooldownWiringCheckpoint: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useListCooldownWiringEvents: () => {
    const event: CooldownWiringEventResponse = {
      id: "ev-1",
      cooldown_id: "cd-1",
      actor: "alice",
      action: "checkpoint",
      comment: "Rewired line 3",
      wiring_info_snapshot: snapshot.value,
      block_count: 1,
      image_count: 0,
      created_at: "2026-01-01T00:00:00Z",
    };
    return { data: { data: { events: [event] } }, isLoading: false };
  },
}));

function renderSnapshot(markdown: string) {
  snapshot.value = markdown;
  const client = new QueryClient();
  const view = render(
    <QueryClientProvider client={client}>
      <CooldownWiringHistory cooldownId="cd-1" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /Rewired line 3/ }));
  return view;
}

describe("CooldownWiringHistory snapshot", () => {
  afterEach(cleanup);

  it("renders unsafe URLs as text and keeps safe ones intact", () => {
    const { container } = renderSnapshot(
      [
        "---",
        "Line 3 moved to port B",
        "---",
        "![evil](javascript:alert(1)) [bad](data:text/html,hi)",
        "[map](<./wiring map.md>) www.example.com",
      ].join("\n"),
    );

    expect(container).toHaveTextContent("Line 3 moved to port B");
    expect(container.querySelector("img")).toBeNull();
    expect(container).toHaveTextContent("evil");
    expect(screen.queryByRole("link", { name: "bad" })).toBeNull();
    expect(screen.getByRole("link", { name: "map" })).toHaveAttribute("href", "./wiring map.md");
    expect(screen.getByRole("link", { name: "www.example.com" })).toHaveAttribute(
      "href",
      "http://www.example.com",
    );
  });
});
