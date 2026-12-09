import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { EvaluationModelSettings } from "../EvaluationModelSettings";

const ISING = { provider: "openai-compatible-evaluation", name: "ising" };
const GEMINI = { provider: "google", name: "gemini-4-neon" };
const agentConfig = vi.hoisted(() => ({ evaluationModels: [] as object[] }));
vi.mock("@/client/agent/agent", () => ({
  useGetAgentConfig: () => ({
    data: { data: { evaluation_models: agentConfig.evaluationModels } },
    isError: false,
  }),
}));

beforeEach(() => {
  localStorage.clear();
  agentConfig.evaluationModels = [ISING, GEMINI];
});

afterEach(cleanup);

describe("EvaluationModelSettings", () => {
  it("chooses the default evaluation model for new evaluations", async () => {
    render(<EvaluationModelSettings />);
    const select = screen.getByLabelText("Default evaluation model") as HTMLSelectElement;
    expect(screen.getByRole("option", { name: "ising (default)" })).toBeTruthy();
    expect(screen.getByText("openai-compatible-evaluation:ising")).toBeTruthy();
    await expectNoA11yViolations();

    fireEvent.change(select, { target: { value: "model:google:gemini-4-neon" } });
    expect(localStorage.getItem("qdash_evaluation_model_key")).toBe("model:google:gemini-4-neon");
    expect(screen.getByText("google:gemini-4-neon")).toBeTruthy();
    expect(screen.getByText("google")).toBeTruthy();
  });

  it("warns when the remembered model is no longer available", async () => {
    localStorage.setItem("qdash_evaluation_model_key", "model:google:gemini-4-neon");
    agentConfig.evaluationModels = [ISING];
    render(<EvaluationModelSettings />);
    expect(screen.getByRole("status").textContent).toContain(
      "Your previous choice, google:gemini-4-neon, is no longer available. Evaluations use ising instead.",
    );
    expect((screen.getByLabelText("Default evaluation model") as HTMLSelectElement).disabled).toBe(
      true,
    );
    await expectNoA11yViolations();
  });

  it("explains when no evaluation model has its API key set", () => {
    agentConfig.evaluationModels = [];
    render(<EvaluationModelSettings />);
    expect(screen.getByText(/No evaluation model is available/)).toBeTruthy();
    expect(screen.getAllByText("No evaluation model available").length).toBeGreaterThan(0);
  });
});
