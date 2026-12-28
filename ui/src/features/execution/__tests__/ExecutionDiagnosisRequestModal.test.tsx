import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { chatModelChoice, evaluationModelChoice } from "@/lib/agentChat/agentModels";
import { expectNoA11yViolations } from "@/test/a11y";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import {
  buildExecutionTriageRequest,
  ExecutionDiagnosisRequestModal,
} from "../ExecutionDiagnosisRequestModal";

const QWEN = { provider: "openai-compatible-chat", name: "qwen", reasoning_effort: "medium" };
const KIMI = { provider: "openai-compatible-chat", name: "kimi", reasoning_effort: "high" };
const GEMINI = { provider: "google", name: "gemini-4-pro" };
const ISING = { provider: "openai-compatible-evaluation", name: "nvidia/Ising" };

const mocks = vi.hoisted(() => ({
  config: undefined as Record<string, unknown> | undefined,
  configError: false,
  mutate: vi.fn(),
  isPending: false,
}));

vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);
vi.mock("@/client/agent/agent", () => ({
  useGetAgentConfig: () => ({
    data: mocks.config ? { data: mocks.config } : undefined,
    isError: mocks.configError,
  }),
}));
vi.mock("@/client/execution/execution", () => ({
  getGetExecutionTriageQueryKey: (executionId: string) => [`/executions/${executionId}/triage`],
  useTriageExecution: () => ({ mutate: mocks.mutate, isPending: mocks.isPending }),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => toast }));

function wrap(ui: ReactNode) {
  const client = new QueryClient();
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function renderModal(onClose = vi.fn(), scope: { qid?: string; taskId?: string } = {}) {
  const view = wrap(
    <ExecutionDiagnosisRequestModal
      isOpen
      onClose={onClose}
      executionId="exec-1"
      scopeLabel={scope.qid ? `CheckRabi · ${scope.qid}` : "Whole execution"}
      {...scope}
    />,
  );
  return { ...view, onClose };
}

function startButton(): HTMLButtonElement {
  return screen.getByRole("button", { name: "Start diagnosis" }) as HTMLButtonElement;
}

function sentBody(): unknown {
  const [[variables]] = mocks.mutate.mock.calls;
  return (variables as { data: unknown }).data;
}

beforeEach(() => {
  localStorage.clear();
  mocks.config = { enabled: true, chat_models: [QWEN, KIMI] };
  mocks.configError = false;
  mocks.isPending = false;
  mocks.mutate.mockImplementation(
    (_variables: unknown, options: { onSuccess?: (response: unknown) => void }) =>
      options.onSuccess?.({ data: { status: "pending" } }),
  );
});

afterEach(() => {
  cleanup();
  resetFeatures();
  vi.clearAllMocks();
});

describe("buildExecutionTriageRequest", () => {
  it("sends the scope, the models, and a thinking level other than auto", () => {
    expect(
      buildExecutionTriageRequest({
        qid: "12",
        taskId: "t-1",
        model: KIMI,
        thinking: "low",
        evaluationModel: GEMINI,
      }),
    ).toEqual({
      include_provenance: true,
      qid: "12",
      task_id: "t-1",
      chat_model: { provider: "openai-compatible-chat", name: "kimi" },
      thinking: "low",
      evaluation_model: { provider: "google", name: "gemini-4-pro" },
    });
    expect(buildExecutionTriageRequest({ model: null, thinking: "auto" })).toEqual({
      include_provenance: true,
    });
    expect(
      buildExecutionTriageRequest({ model: null, thinking: "auto", includeProvenance: false }),
    ).toEqual({ include_provenance: false });
  });
});

describe("ExecutionDiagnosisRequestModal", () => {
  it("gives the reason once and starts nothing on a server without the Agent Runtime", async () => {
    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    mocks.config = { enabled: true, chat_models: [] };
    renderModal();

    expect(screen.getByRole("note")).toHaveTextContent("Docker Compose only.");
    expect(startButton()).toBeDisabled();
    // Advice about API keys would point at the wrong cause.
    expect(screen.queryByText(/No chat model is available/)).toBeNull();
    await expectNoA11yViolations(screen.getByRole("dialog"));
  });

  it("defaults to the Settings chat model and sends it explicitly", async () => {
    chatModelChoice.write("model:openai-compatible-chat:kimi");
    renderModal();

    const model = screen.getByRole("combobox", { name: "Agent model" }) as HTMLSelectElement;
    expect(model.selectedOptions[0].textContent).toBe("kimi");
    expect(screen.getByRole("option", { name: "qwen (default)" })).toBeTruthy();
    expect(
      (screen.getByRole("combobox", { name: "Thinking" }) as HTMLSelectElement).selectedOptions[0]
        .textContent,
    ).toMatch(/^Auto \(high\)/);
    expect(screen.getByTestId("request-summary").textContent).toContain("kimi");
    expect(screen.getByTestId("request-summary").textContent).toContain("read-only");

    fireEvent.click(startButton());

    expect(sentBody()).toEqual({
      include_provenance: true,
      chat_model: { provider: "openai-compatible-chat", name: "kimi" },
    });
    await expectNoA11yViolations();
  });

  it("hands the created diagnosis to the caller before closing", () => {
    const onStarted = vi.fn();
    const onClose = vi.fn();
    wrap(
      <ExecutionDiagnosisRequestModal
        isOpen
        onClose={onClose}
        executionId="exec-1"
        scopeLabel="Whole execution"
        onStarted={onStarted}
      />,
    );

    fireEvent.click(startButton());

    expect(onStarted).toHaveBeenCalledWith({ status: "pending" });
    expect(onClose).toHaveBeenCalled();
  });

  it("overrides the model and thinking for one request without touching Settings", () => {
    const { onClose } = renderModal(vi.fn(), { qid: "12", taskId: "spec-12" });

    fireEvent.change(screen.getByRole("combobox", { name: "Agent model" }), {
      target: { value: "model:openai-compatible-chat:kimi" },
    });
    fireEvent.change(screen.getByRole("combobox", { name: "Thinking" }), {
      target: { value: "off" },
    });
    expect(screen.getByTestId("request-summary").textContent).toContain("thinking Off");
    fireEvent.click(startButton());

    expect(mocks.mutate).toHaveBeenCalledWith(
      {
        executionId: "exec-1",
        data: {
          include_provenance: true,
          qid: "12",
          task_id: "spec-12",
          chat_model: { provider: "openai-compatible-chat", name: "kimi" },
          thinking: "off",
        },
      },
      expect.any(Object),
    );
    expect(chatModelChoice.read()).toBe("default");
    expect(onClose).toHaveBeenCalled();
  });

  it.each(["claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-6"])(
    "runs Off at Low on %s, which always thinks, and keeps Low after switching away",
    (name) => {
      mocks.config = { enabled: true, chat_models: [QWEN, { provider: "anthropic", name }] };
      renderModal();
      const thinking = () =>
        screen.getByRole("combobox", { name: "Thinking" }) as HTMLSelectElement;
      fireEvent.change(thinking(), { target: { value: "off" } });
      expect(screen.getByRole("option", { name: /^Off/ })).toBeTruthy();

      fireEvent.change(screen.getByRole("combobox", { name: "Agent model" }), {
        target: { value: `model:anthropic:${name}` },
      });
      expect(screen.queryByRole("option", { name: /^Off/ })).toBeNull();
      expect(thinking().value).toBe("low");
      expect(thinking().selectedOptions[0].textContent).toMatch(/always thinks/);
      expect(screen.getByTestId("request-summary").textContent).toContain("thinking Low");

      // Back on a model that can turn thinking off, the choice stays Low rather than Off.
      fireEvent.change(screen.getByRole("combobox", { name: "Agent model" }), {
        target: { value: "model:openai-compatible-chat:qwen" },
      });
      expect(screen.getByRole("option", { name: /^Off/ })).toBeTruthy();
      expect(thinking().value).toBe("low");
    },
  );

  it("sends Low, never Off, when the Settings default always thinks", () => {
    mocks.config = {
      enabled: true,
      chat_models: [{ provider: "anthropic", name: "claude-opus-5-6" }, QWEN],
    };
    renderModal();
    expect(screen.queryByRole("option", { name: /^Off/ })).toBeNull();
    const model = screen.getByRole("combobox", { name: "Agent model" });
    fireEvent.change(model, { target: { value: "model:openai-compatible-chat:qwen" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Thinking" }), {
      target: { value: "off" },
    });
    fireEvent.change(model, { target: { value: "default" } });

    fireEvent.click(startButton());

    expect(sentBody()).toEqual({
      include_provenance: true,
      chat_model: { provider: "anthropic", name: "claude-opus-5-6" },
      thinking: "low",
    });
  });

  it("starts from the Settings default again after it closes", () => {
    const onClose = vi.fn();
    const { rerender } = renderModal(onClose);
    fireEvent.change(screen.getByRole("combobox", { name: "Agent model" }), {
      target: { value: "model:openai-compatible-chat:kimi" },
    });
    fireEvent.change(screen.getByRole("combobox", { name: "Thinking" }), {
      target: { value: "high" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalled();
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <ExecutionDiagnosisRequestModal
          isOpen
          onClose={onClose}
          executionId="exec-1"
          scopeLabel="Whole execution"
        />
      </QueryClientProvider>,
    );

    expect((screen.getByRole("combobox", { name: "Agent model" }) as HTMLSelectElement).value).toBe(
      "default",
    );
    expect((screen.getByRole("combobox", { name: "Thinking" }) as HTMLSelectElement).value).toBe(
      "auto",
    );
  });

  it("reads provenance by default and can diagnose without it, for comparison", async () => {
    const onClose = vi.fn();
    const { rerender } = renderModal(onClose);

    const toggle = screen.getByRole("checkbox", {
      name: "Read chip-scoped parameter history & lineage",
    }) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(screen.getByTestId("request-summary").textContent).toContain(
      "reading chip-scoped provenance",
    );
    fireEvent.click(toggle);
    expect(screen.getByTestId("request-summary").textContent).toContain("without provenance");
    await expectNoA11yViolations();
    fireEvent.click(startButton());

    expect(sentBody()).toEqual({
      include_provenance: false,
      chat_model: { provider: "openai-compatible-chat", name: "qwen" },
    });
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <ExecutionDiagnosisRequestModal
          isOpen
          onClose={onClose}
          executionId="exec-1"
          scopeLabel="Whole execution"
        />
      </QueryClientProvider>,
    );
    // A new request starts with provenance on again.
    expect(
      (
        screen.getByRole("checkbox", {
          name: "Read chip-scoped parameter history & lineage",
        }) as HTMLInputElement
      ).checked,
    ).toBe(true);
  });

  it("keeps the request closed while the model list loads", () => {
    mocks.config = undefined;
    renderModal();

    expect(startButton().disabled).toBe(true);
    expect(screen.queryByRole("combobox", { name: "Agent model" })).toBeNull();
  });

  it("explains that no chat model has its API key set", async () => {
    mocks.config = { enabled: true, chat_models: [] };
    renderModal();

    expect(startButton().disabled).toBe(true);
    expect(screen.getByRole("status").textContent).toContain("No chat model is available");
    await expectNoA11yViolations();
  });

  it("defaults to the Settings evaluation model and sends it explicitly", async () => {
    mocks.config = { enabled: true, chat_models: [QWEN, KIMI], evaluation_models: [GEMINI, ISING] };
    evaluationModelChoice.write("model:openai-compatible-evaluation:nvidia/Ising");
    renderModal();

    const evaluation = screen.getByRole("combobox", {
      name: "Evaluation model",
    }) as HTMLSelectElement;
    expect(evaluation.selectedOptions[0].textContent).toBe("nvidia/Ising");
    expect(screen.getByRole("option", { name: "gemini-4-pro (default)" })).toBeTruthy();
    expect(screen.getByTestId("request-summary").textContent).toContain(
      "evaluating figures with nvidia/Ising",
    );

    fireEvent.click(startButton());

    expect(sentBody()).toEqual({
      include_provenance: true,
      chat_model: { provider: "openai-compatible-chat", name: "qwen" },
      evaluation_model: { provider: "openai-compatible-evaluation", name: "nvidia/Ising" },
    });
    await expectNoA11yViolations();
  });

  it("overrides the evaluation model for one request and resets it on close", () => {
    mocks.config = { enabled: true, chat_models: [QWEN], evaluation_models: [GEMINI, ISING] };
    const onClose = vi.fn();
    const { rerender } = renderModal(onClose);

    fireEvent.change(screen.getByRole("combobox", { name: "Evaluation model" }), {
      target: { value: "model:openai-compatible-evaluation:nvidia/Ising" },
    });
    expect(screen.getByTestId("request-summary").textContent).toContain("nvidia/Ising");
    expect(evaluationModelChoice.read()).toBe("default");

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <ExecutionDiagnosisRequestModal
          isOpen
          onClose={onClose}
          executionId="exec-1"
          scopeLabel="Whole execution"
        />
      </QueryClientProvider>,
    );

    expect(
      (screen.getByRole("combobox", { name: "Evaluation model" }) as HTMLSelectElement).value,
    ).toBe("default");
    fireEvent.click(startButton());
    expect(sentBody()).toEqual({
      include_provenance: true,
      chat_model: { provider: "openai-compatible-chat", name: "qwen" },
      evaluation_model: { provider: "google", name: "gemini-4-pro" },
    });
    expect(evaluationModelChoice.read()).toBe("default");
  });

  it("still diagnoses when no evaluation model is available", () => {
    mocks.config = { enabled: true, chat_models: [QWEN], evaluation_models: [] };
    renderModal();

    expect(screen.queryByRole("combobox", { name: "Evaluation model" })).toBeNull();
    expect(screen.getByTestId("evaluation-model-fallback").textContent).toContain(
      "qcal_evaluate uses its default fallback",
    );
    expect(screen.getByTestId("request-summary").textContent).toContain(
      "evaluating figures with qcal_evaluate's default fallback",
    );
    expect(startButton().disabled).toBe(false);

    fireEvent.click(startButton());
    expect(sentBody()).toEqual({
      include_provenance: true,
      chat_model: { provider: "openai-compatible-chat", name: "qwen" },
    });
  });

  it("leaves the server's default in force when the model list fails to load", () => {
    mocks.config = undefined;
    mocks.configError = true;
    renderModal();

    expect(screen.getByTestId("request-summary").textContent).toContain(
      "the server's default model",
    );
    fireEvent.click(startButton());
    expect(sentBody()).toEqual({ include_provenance: true });
  });
});
