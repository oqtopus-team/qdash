import { describe, expect, it } from "vite-plus/test";

import { newFlowTemplateHref, pickDefaultTemplate } from "@/lib/flowTemplates";
import type { FlowTemplate } from "@/schemas";

function template(id: string, backend = "qubex"): FlowTemplate {
  return {
    id,
    name: id,
    description: "",
    category: "basic",
    backend,
    filename: `${id}.py`,
    function_name: id,
  };
}

describe("pickDefaultTemplate", () => {
  it("prefers the simple template", () => {
    expect(pickDefaultTemplate([template("bringup"), template("simple")])?.id).toBe("simple");
  });

  it("falls back to the first template of the backend", () => {
    expect(
      pickDefaultTemplate([template("qubex_emulator_calibration", "qubex_emulator")])?.id,
    ).toBe("qubex_emulator_calibration");
  });

  it("returns null when the backend has no templates", () => {
    expect(pickDefaultTemplate([])).toBeNull();
  });

  it("opens the requested template when the backend lists it", () => {
    const templates = [template("simple"), template("bringup")];
    expect(pickDefaultTemplate(templates, "bringup")?.id).toBe("bringup");
    expect(pickDefaultTemplate(templates, "qubex_emulator_calibration")?.id).toBe("simple");
  });
});

describe("newFlowTemplateHref", () => {
  it("preserves the created chip in the editor URL", () => {
    const url = new URL(
      newFlowTemplateHref("qubex_emulator", "qubex_emulator_calibration", "emu-4q"),
      "http://localhost",
    );
    expect(url.searchParams.get("chip_id")).toBe("emu-4q");
  });
  it("names the backend and the template", () => {
    expect(newFlowTemplateHref("qubex_emulator", "qubex_emulator_calibration")).toBe(
      "/workflow/new?backend=qubex_emulator&template=qubex_emulator_calibration",
    );
  });
});
