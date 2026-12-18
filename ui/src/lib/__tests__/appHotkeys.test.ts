import {
  findAppHotkeyConflicts,
  formatForDisplay,
  HOTKEY_PLATFORMS,
  resolveHotkeys,
  validateHotkey,
} from "@tanstack/react-hotkeys";
import { describe, expect, it } from "vite-plus/test";

import { appHotkeys, HOTKEY_GROUPS } from "@/lib/appHotkeys";

describe("appHotkeys", () => {
  it("declares no hotkeys that collide on any platform", () => {
    expect(findAppHotkeyConflicts(appHotkeys)).toEqual([]);
  });

  it("gives every hotkey a valid binding, a name, and a listed group", () => {
    for (const appHotkey of Object.values(appHotkeys)) {
      const { defaultHotkey, meta } = appHotkey;
      for (const platform of HOTKEY_PLATFORMS) {
        const bindings = resolveHotkeys(defaultHotkey, platform);
        expect(bindings.length, `${appHotkey.id} on ${platform}`).toBeGreaterThan(0);
        for (const binding of bindings) {
          expect(validateHotkey(binding), appHotkey.id).toMatchObject({ valid: true });
        }
      }
      expect(meta?.name, appHotkey.id).toBeTruthy();
      expect(HOTKEY_GROUPS, appHotkey.id).toContain(meta?.group);
    }
  });

  it("labels Mod with the platform's modifier", () => {
    const save = appHotkeys["metricScript.save"].defaultHotkey;
    expect(formatForDisplay(save, { platform: "mac" })).toBe("⌘ S");
    expect(formatForDisplay(save, { platform: "windows" })).toBe("Ctrl+S");
  });
});
