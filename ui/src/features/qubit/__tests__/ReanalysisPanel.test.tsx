import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { ReanalysisPanel } from "@/features/qubit/ReanalysisPanel";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  mutate: vi.fn(),
  reset: vi.fn(),
  state: {
    isPending: false,
    isError: false,
    error: null as unknown,
    data: undefined as unknown,
  },
}));

vi.mock("@/components/charts/Plot", () => ({ default: () => null }));

vi.mock("@/client/chip/chip", () => {
  const useMutation = () => ({
    mutate: mocks.mutate,
    reset: mocks.reset,
    ...mocks.state,
  });
  return {
    useReanalyzeResonatorSpectroscopy: useMutation,
    useReanalyzeQubitSpectroscopy: useMutation,
  };
});

/** Renders the panel for the given task name. */
function renderPanel(taskName: string, sourceTaskId: string | null = "task-1") {
  return render(
    <ReanalysisPanel
      chipId="chip-1"
      qubitId="Q00"
      taskName={taskName}
      sourceTaskId={sourceTaskId}
    />,
  );
}

/** Sets the numeric field with the given label in one change, as a paste does, and leaves it. */
function setField(label: string, value: string) {
  const input = screen.getByLabelText(label);
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value } });
  fireEvent.blur(input);
}

/** Picks the option with the given name from the select with the given label. */
function pickOption(label: string, name: string) {
  fireEvent.click(screen.getByRole("combobox", { name: label }));
  // Base UI commits a mouse click on an item only after a pointerdown on that item.
  const option = screen.getByRole("option", { name });
  fireEvent.pointerDown(option, { pointerType: "mouse" });
  fireEvent.click(option);
}

const ESTIMATOR = "bare_shift_estimator_type";
const MANUAL = "manual — specify high/low power explicitly";
const AUTO = "auto — detect from FFT energy";
const ORIGINAL = "(use original task setting)";

/** Clicks the Preview submit button. */
function submit() {
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
}

describe("ReanalysisPanel", () => {
  afterEach(() => {
    cleanup();
    mocks.mutate.mockReset();
    mocks.reset.mockReset();
    mocks.state.isError = false;
    mocks.state.error = null;
    mocks.state.data = undefined;
  });

  describe("result", () => {
    const result = (sourceTaskId: string | null) => ({
      data: {
        figure: { data: [], layout: {} },
        output_parameters: [{ name: "readout_frequency", value: 6.3, unit: "GHz" }],
        source_task_id: sourceTaskId,
      },
    });

    it("shows the end of the stored source task id", () => {
      mocks.state.data = result("execution-123456789012");
      renderPanel("CheckResonatorSpectroscopy");
      expect(screen.getByText("123456789012")).toBeTruthy();
    });

    it("labels a result without a source task as an inline figure", () => {
      mocks.state.data = result(null);
      renderPanel("CheckResonatorSpectroscopy");
      expect(screen.getByText("inline figure")).toBeTruthy();
      expect(screen.getByText("readout_frequency")).toBeTruthy();
    });
  });

  it("renders nothing for unsupported tasks", () => {
    const { container } = renderPanel("OtherTask");
    expect(container.firstChild).toBeNull();
  });

  describe.each([
    ["CheckResonatorSpectroscopy", "num_resonators"],
    ["CheckQubitSpectroscopy", "top_power (dB)"],
  ])("%s frequency window", (task, otherField) => {
    it("submits frequency_min and frequency_max in GHz", async () => {
      renderPanel(task);
      setField("frequency_min (GHz)", "7.3");
      setField("frequency_max (GHz)", "7.9");
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters).toMatchObject({
        frequency_min: 7.3,
        frequency_max: 7.9,
      });
    });

    it("submits a one-sided window", async () => {
      renderPanel(task);
      setField("frequency_max (GHz)", "10.4");
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters).toMatchObject({
        frequency_min: null,
        frequency_max: 10.4,
      });
    });

    it.each([
      ["7.9", "7.3"],
      ["7.3", "7.3"],
    ])("rejects frequency_min=%s with frequency_max=%s", async (min, max) => {
      renderPanel(task);
      setField("frequency_min (GHz)", min);
      setField("frequency_max (GHz)", max);
      submit();

      const error = await screen.findByText("Must be greater than frequency_min");
      const input = screen.getByLabelText("frequency_max (GHz)");
      expect(input.getAttribute("aria-invalid")).toBe("true");
      expect(input.getAttribute("aria-describedby")).toBe(error.id);
      expect(screen.getByLabelText("frequency_min (GHz)").getAttribute("aria-invalid")).toBe(
        "false",
      );
      expect(mocks.mutate).not.toHaveBeenCalled();
    });

    it("drops a non-finite edge pasted in one go instead of submitting it", async () => {
      renderPanel(task);
      setField("frequency_min (GHz)", "1e999");
      setField("frequency_max (GHz)", "7.9");

      expect((screen.getByLabelText("frequency_min (GHz)") as HTMLInputElement).value).toBe("");
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters).toMatchObject({
        frequency_min: null,
        frequency_max: 7.9,
      });
      expect(screen.queryByText("Must be a number")).toBeNull();
    });

    it("focuses the first invalid field on submit", async () => {
      renderPanel(task);
      setField("frequency_min (GHz)", "7.9");
      setField("frequency_max (GHz)", "7.3");
      submit();

      await screen.findByText("Must be greater than frequency_min");
      expect(document.activeElement).toBe(screen.getByLabelText("frequency_max (GHz)"));
    });

    it("keeps the full precision of a typed frequency", async () => {
      renderPanel(task);
      setField("frequency_min (GHz)", "7.123456789");
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters.frequency_min).toBe(7.123456789);
      expect((screen.getByLabelText("frequency_min (GHz)") as HTMLInputElement).value).toBe(
        "7.123456789",
      );
    });

    it("shows the fallback of an empty edge as a placeholder", () => {
      renderPanel(task);
      expect(screen.getByLabelText("frequency_min (GHz)").getAttribute("placeholder")).toBe(
        "full sweep",
      );
    });

    it("clears the window on reset", async () => {
      renderPanel(task);
      setField("frequency_min (GHz)", "7.3");
      setField(otherField, "4");
      fireEvent.click(screen.getByRole("button", { name: "Reset" }));

      await waitFor(() =>
        expect((screen.getByLabelText("frequency_min (GHz)") as HTMLInputElement).value).toBe(""),
      );
    });
  });

  describe("resonator form", () => {
    const TASK = "CheckResonatorSpectroscopy";

    it("submits nulls when every field is empty", async () => {
      renderPanel(TASK);
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate).toHaveBeenCalledWith({
        chipId: "chip-1",
        qid: "Q00",
        data: {
          source_task_id: "task-1",
          parameters: {
            frequency_min: null,
            frequency_max: null,
            num_resonators: null,
            high_power_min: null,
            high_power_max: null,
            low_power: null,
            bare_shift_estimator_type: null,
            bare_shift_strength_limit: null,
          },
        },
      });
    });

    it("submits normalized numbers in manual mode", async () => {
      renderPanel(TASK, null);
      setField("num_resonators", "4");
      pickOption(ESTIMATOR, MANUAL);
      setField("high_power_min (dB)", "-20");
      setField("high_power_max (dB)", "0.5");
      setField("low_power (dB)", "-30");
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data).toEqual({
        source_task_id: null,
        parameters: {
          frequency_min: null,
          frequency_max: null,
          num_resonators: 4,
          high_power_min: -20,
          high_power_max: 0.5,
          low_power: -30,
          bare_shift_estimator_type: "config",
          bare_shift_strength_limit: null,
        },
      });
    });

    it.each(["1.5", "0", "-2"])("rejects num_resonators=%s with a field error", async (value) => {
      renderPanel(TASK);
      setField("num_resonators", value);
      submit();

      const error = await screen.findByText("Must be a positive integer");
      const input = screen.getByLabelText("num_resonators");
      expect(input.getAttribute("aria-invalid")).toBe("true");
      expect(input.getAttribute("aria-describedby")).toBe(error.id);
      expect(input.closest(".input")?.classList).toContain("input-error");
      expect(mocks.mutate).not.toHaveBeenCalled();
    });

    it("steps num_resonators by whole numbers and stops at 1", () => {
      renderPanel(TASK);
      const input = screen.getByLabelText("num_resonators") as HTMLInputElement;

      fireEvent.keyDown(input, { key: "ArrowUp" });
      expect(input.value).toBe("1");
      fireEvent.keyDown(input, { key: "ArrowUp" });
      expect(input.value).toBe("2");
      fireEvent.keyDown(input, { key: "ArrowDown" });
      fireEvent.keyDown(input, { key: "ArrowDown" });
      expect(input.value).toBe("1");
    });

    it("nulls and ignores disabled power fields in auto mode", async () => {
      renderPanel(TASK);
      setField("high_power_min (dB)", "-20");
      setField("low_power (dB)", "-30");
      pickOption(ESTIMATOR, AUTO);
      setField("bare_shift_strength_limit", "4");

      expect((screen.getByLabelText("high_power_min (dB)") as HTMLInputElement).disabled).toBe(
        true,
      );
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters).toEqual({
        frequency_min: null,
        frequency_max: null,
        num_resonators: null,
        high_power_min: null,
        high_power_max: null,
        low_power: null,
        bare_shift_estimator_type: "high_frequency_strength",
        bare_shift_strength_limit: 4,
      });
    });

    it("nulls the strength limit in manual mode and keeps it in auto mode", async () => {
      renderPanel(TASK);
      pickOption(ESTIMATOR, AUTO);
      setField("bare_shift_strength_limit", "4");
      pickOption(ESTIMATOR, MANUAL);
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters.bare_shift_strength_limit).toBeNull();

      pickOption(ESTIMATOR, AUTO);
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(2));
      expect(mocks.mutate.mock.calls[1][0].data.parameters.bare_shift_strength_limit).toBe(4);
    });

    it("starts on the original estimator setting and can return to it", async () => {
      renderPanel(TASK);
      const estimator = screen.getByRole("combobox", { name: ESTIMATOR });
      expect(estimator.textContent).toContain(ORIGINAL);

      pickOption(ESTIMATOR, AUTO);
      expect(estimator.textContent).toContain(AUTO);
      pickOption(ESTIMATOR, ORIGINAL);
      expect(estimator.textContent).toContain(ORIGINAL);
      expect((screen.getByLabelText("high_power_min (dB)") as HTMLInputElement).disabled).toBe(
        false,
      );
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters.bare_shift_estimator_type).toBeNull();
    });

    it("resets the estimator to the original task setting", async () => {
      renderPanel(TASK);
      pickOption(ESTIMATOR, AUTO);
      fireEvent.click(screen.getByRole("button", { name: "Reset" }));

      await waitFor(() =>
        expect(screen.getByRole("combobox", { name: ESTIMATOR }).textContent).toContain(ORIGINAL),
      );
    });

    it("picks an estimator inside a modal dialog", () => {
      render(
        <Dialog open>
          <DialogContent>
            <DialogTitle>Task detail</DialogTitle>
            <DialogDescription>Reanalysis</DialogDescription>
            <ReanalysisPanel chipId="chip-1" qubitId="Q00" taskName={TASK} sourceTaskId="task-1" />
          </DialogContent>
        </Dialog>,
      );
      const strengthLimit = screen.getByLabelText("bare_shift_strength_limit") as HTMLInputElement;
      expect(strengthLimit.disabled).toBe(true);

      fireEvent.click(screen.getByRole("combobox", { name: ESTIMATOR }));
      // A modal dialog makes everything outside it inert, so the option has to be inside it.
      // happy-dom does not enforce that, hence the containment check.
      const option = screen.getByRole("option", { name: AUTO });
      expect(screen.getByRole("dialog").contains(option)).toBe(true);
      fireEvent.pointerDown(option, { pointerType: "mouse" });
      fireEvent.click(option);

      expect(strengthLimit.disabled).toBe(false);
    });

    it("renders a mutation error separately from field errors", async () => {
      mocks.state.isError = true;
      mocks.state.error = new Error("boom");
      renderPanel(TASK);

      expect(screen.getByText("Reanalysis failed: boom")).toBeTruthy();
      expect(screen.queryByText("Must be a positive integer")).toBeNull();
      expect(screen.getByLabelText("num_resonators").getAttribute("aria-invalid")).toBe("false");
    });

    it("clears values and the mutation on reset", async () => {
      renderPanel(TASK);
      setField("num_resonators", "3");
      fireEvent.click(screen.getByRole("button", { name: "Reset" }));

      await waitFor(() =>
        expect((screen.getByLabelText("num_resonators") as HTMLInputElement).value).toBe(""),
      );
      expect(mocks.reset).toHaveBeenCalledTimes(1);
    });

    it("has no accessibility violations with a field error", async () => {
      renderPanel(TASK);
      setField("num_resonators", "0");
      submit();

      await screen.findByText("Must be a positive integer");
      await expectNoA11yViolations();
    });

    // Checked while the list is open: happy-dom keeps the closed listbox mounted, which axe then
    // reports as an unnamed input field.
    it("has no accessibility violations with the estimator list open", async () => {
      renderPanel(TASK);
      fireEvent.click(screen.getByRole("combobox", { name: ESTIMATOR }));
      expect(screen.getByRole("listbox")).toBeTruthy();

      await act(async () => {
        await expectNoA11yViolations();
      });
    });

    it("keeps ids unique when rendered twice", () => {
      render(
        <>
          <ReanalysisPanel chipId="c" qubitId="Q00" taskName={TASK} />
          <ReanalysisPanel chipId="c" qubitId="Q01" taskName={TASK} />
        </>,
      );
      const inputs = screen.getAllByLabelText("num_resonators");
      expect(inputs).toHaveLength(2);
      expect(inputs[0].id).not.toBe(inputs[1].id);
    });
  });

  describe("qubit form", () => {
    const TASK = "CheckQubitSpectroscopy";

    it("submits nulls and retry_with_trim=null by default", async () => {
      renderPanel(TASK);
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters).toEqual({
        frequency_min: null,
        frequency_max: null,
        binarize_threshold_sigma_plus: null,
        binarize_threshold_sigma_minus: null,
        top_power: null,
        f01_height_min: null,
        f12_distance_min: null,
        f12_distance_max: null,
        f12_height_min: null,
        retry_with_trim: null,
      });
    });

    it("submits parsed numbers and retry_with_trim=true", async () => {
      renderPanel(TASK);
      setField("binarize_threshold_sigma_plus", "3.5");
      setField("binarize_threshold_sigma_minus", "-2");
      setField("f12_distance_min (GHz)", "0.125");
      fireEvent.click(screen.getByLabelText("retry_with_trim"));
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters).toEqual({
        frequency_min: null,
        frequency_max: null,
        binarize_threshold_sigma_plus: 3.5,
        binarize_threshold_sigma_minus: -2,
        top_power: null,
        f01_height_min: null,
        f12_distance_min: 0.125,
        f12_distance_max: null,
        f12_height_min: null,
        retry_with_trim: true,
      });
    });

    it("drops a non-finite number pasted in one go instead of submitting it", async () => {
      renderPanel(TASK);
      setField("top_power (dB)", "1e999");
      submit();

      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
      expect(mocks.mutate.mock.calls[0][0].data.parameters.top_power).toBeNull();
      expect(screen.queryByText("Must be a number")).toBeNull();
    });

    it("renders a mutation error without field errors", () => {
      mocks.state.isError = true;
      mocks.state.error = new Error("server down");
      renderPanel(TASK);

      expect(screen.getByText("Reanalysis failed: server down")).toBeTruthy();
      expect(screen.queryByText("Must be a number")).toBeNull();
    });

    it("has no accessibility violations", async () => {
      renderPanel(TASK);
      await expectNoA11yViolations();
    });
  });
});
