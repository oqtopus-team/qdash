import { useState } from "react";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useForm } from "react-hook-form";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { PasswordField } from "@/components/ui/PasswordField";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(cleanup);

function input(name = "Password") {
  return screen.getByLabelText(name, { selector: "input" }) as HTMLInputElement;
}

function toggle(name = "Show password") {
  return screen.getByRole("button", { name });
}

function ControlledField({ onChange }: { onChange?: (visible: boolean) => void }) {
  const [visible, setVisible] = useState(false);
  return (
    <>
      <PasswordField
        aria-label="Secret"
        toggleLabel="Show secret"
        visible={visible}
        onVisibleChange={(next) => {
          setVisible(next);
          onChange?.(next);
        }}
        defaultValue="hunter2"
      />
      <output>{visible ? "shown" : "hidden"}</output>
    </>
  );
}

/** States of the mounted icons; the previous one stays until its fade ends. */
function icon() {
  return Array.from(toggle().querySelectorAll("[data-state]"), (node) =>
    node.getAttribute("data-state"),
  );
}

describe("PasswordField", () => {
  it("swaps the icon with the visibility, including the reset on submit", async () => {
    render(
      <form onSubmit={(event) => event.preventDefault()}>
        <PasswordField label="Password" />
      </form>,
    );
    expect(icon()).toEqual(["hidden"]);

    fireEvent.click(toggle());
    await waitFor(() => expect(icon()).toEqual(["revealed"]));
    expect(toggle().querySelector("svg")?.closest("[aria-hidden='true']")).not.toBeNull();
    await expectNoA11yViolations();

    fireEvent.submit(input().closest("form")!);
    await waitFor(() => expect(icon()).toEqual(["hidden"]));
  });

  it("toggles visibility on its own when uncontrolled", async () => {
    render(<PasswordField label="Password" defaultValue="hunter2" />);

    expect(input().type).toBe("password");
    expect(toggle().getAttribute("aria-pressed")).toBe("false");
    expect(toggle().getAttribute("aria-controls")).toBe(input().id);

    fireEvent.click(toggle());
    expect(input().type).toBe("text");
    expect(toggle().getAttribute("aria-pressed")).toBe("true");
    // The label stays stable; the pressed state carries the change.
    expect(toggle().getAttribute("aria-label")).toBe("Show password");

    fireEvent.click(toggle());
    expect(input().type).toBe("password");
    await expectNoA11yViolations();
  });

  it("starts revealed when defaultVisible is set", async () => {
    render(<PasswordField label="Password" defaultVisible />);

    await waitFor(() => expect(input().type).toBe("text"));
  });

  it("follows the controlled visible prop and reports toggle presses", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    expect(input("Secret").type).toBe("password");
    fireEvent.click(toggle("Show secret"));

    expect(onChange).toHaveBeenLastCalledWith(true);
    expect(input("Secret").type).toBe("text");
    expect(screen.getByText("shown")).toBeTruthy();
  });

  it("hides the value again when the owning form is submitted", () => {
    const onChange = vi.fn();
    render(
      <form onSubmit={(event) => event.preventDefault()}>
        <PasswordField label="Password" onVisibleChange={onChange} />
        <button type="submit">Save</button>
      </form>,
    );

    fireEvent.click(toggle());
    expect(input().type).toBe("text");

    fireEvent.submit(screen.getByRole("button", { name: "Save" }).closest("form")!);

    expect(onChange).toHaveBeenLastCalledWith(false);
    expect(input().type).toBe("password");
  });

  it("disables both the input and the toggle", () => {
    render(<PasswordField label="Password" disabled />);

    expect(input().disabled).toBe(true);
    expect((toggle() as HTMLButtonElement).disabled).toBe(true);
  });

  it("keeps a read-only value revealable", () => {
    render(<PasswordField aria-label="Token" value="abc123" readOnly />);

    expect(input("Token").readOnly).toBe(true);
    fireEvent.click(toggle());
    expect(input("Token").type).toBe("text");
    expect(input("Token").value).toBe("abc123");
  });

  it("marks the field invalid and links its description", async () => {
    render(
      <>
        <PasswordField label="Password" invalid aria-describedby="password-error" />
        <p id="password-error">Password is required</p>
      </>,
    );

    expect(input().getAttribute("aria-invalid")).toBe("true");
    expect(input().getAttribute("aria-describedby")).toBe("password-error");
    expect(input().closest(".input")?.classList.contains("input-error")).toBe(true);
    await expectNoA11yViolations();
  });

  it("forwards React Hook Form registration and the ref", async () => {
    const onSubmit = vi.fn();

    function Form() {
      const { register, handleSubmit } = useForm({ defaultValues: { secret: "" } });
      return (
        <form onSubmit={handleSubmit(onSubmit)}>
          <PasswordField label="Password" autoComplete="new-password" {...register("secret")} />
          <button type="submit">Save</button>
        </form>
      );
    }

    render(<Form />);
    expect(input().name).toBe("secret");
    expect(input().getAttribute("autocomplete")).toBe("new-password");

    fireEvent.change(input(), { target: { value: "s3cret" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(onSubmit).toHaveBeenCalledWith({ secret: "s3cret" }, expect.anything()),
    );
  });
});
