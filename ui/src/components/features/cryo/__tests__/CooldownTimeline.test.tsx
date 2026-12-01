import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { CooldownTimeline } from "@/components/features/cryo/CooldownTimeline";

const cooldowns = [
  {
    cooldown_id: "cd-1",
    started_at: "2026-01-01T00:00:00Z",
    ended_at: "2026-01-10T00:00:00Z",
    chip_ids: ["64Qv1"],
  },
  {
    cooldown_id: "cd-2",
    started_at: "2026-01-12T00:00:00Z",
    ended_at: null,
    chip_ids: ["144Qv2"],
  },
];

describe("CooldownTimeline", () => {
  afterEach(cleanup);

  it("renders chip legend badges with theme-aware colors", () => {
    render(<CooldownTimeline cooldowns={cooldowns} selectedId={null} onSelect={() => {}} />);

    for (const chipId of ["64Qv1", "144Qv2"]) {
      // The chip ID also labels its bar; the legend badge is the bordered pill.
      const badge = screen
        .getAllByText(chipId)
        .find((element) => element.className.includes("rounded-full border"));
      expect(badge).toBeDefined();
      if (!badge) continue;
      // Light-only tints (bg-*-50, text-*-800) lose contrast on dark DaisyUI themes.
      expect(badge.className).toContain("text-base-content");
      expect(badge.className).not.toMatch(/\bbg-\w+-50\b/);
      expect(badge.className).not.toMatch(/\btext-\w+-[89]00\b/);
    }
  });

  it("draws the cyan legend dot toward base-content so it stays visible in every theme", () => {
    // Chip "5" hashes to the cyan palette entry.
    render(
      <CooldownTimeline
        cooldowns={[{ ...cooldowns[0], chip_ids: ["5"] }]}
        selectedId={null}
        onSelect={() => {}}
      />,
    );

    const badge = screen
      .getAllByText("5")
      .find((element) => element.className.includes("rounded-full border"));
    const dot = badge?.querySelector("span.rounded-full");
    expect(badge?.className).toContain("bg-cyan-500/15");
    // A fixed cyan-700 dot falls below 3:1 on the tinted badge in dark themes.
    expect(dot?.className).not.toMatch(/\bbg-cyan-\d+\b/);
    expect(dot?.className).toContain("var(--color-base-content)");
  });
});
