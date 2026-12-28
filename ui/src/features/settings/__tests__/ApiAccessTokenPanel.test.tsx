import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ApiAccessTokenPanel } from "@/features/settings/ApiAccessTokenPanel";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({ copyText: vi.fn(), error: vi.fn() }));
vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));

const TOKEN = "token-abcdef-123456";

vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ accessToken: TOKEN }) }));
vi.mock("@/contexts/ProjectContext", () => ({ useProject: () => ({ projectId: "proj-1" }) }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: mocks.error }) }));

function curlPreview() {
  return document.querySelector(".mockup-code")?.textContent ?? "";
}

describe("ApiAccessTokenPanel", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("confirms each copy on its own button and resets after two seconds", async () => {
    vi.useFakeTimers();
    mocks.copyText.mockResolvedValue(undefined);
    render(<ApiAccessTokenPanel />);
    const copyToken = screen.getByRole("button", { name: "Copy" });
    const copyCurl = screen.getByRole("button", { name: "Copy curl command" });

    await act(async () => {
      fireEvent.click(copyToken);
    });
    expect(mocks.copyText).toHaveBeenCalledWith(TOKEN);
    expect(copyToken.textContent).toBe("Copied!");
    expect(copyToken.classList).toContain("btn-success");
    // The check takes the button's text color, which contrasts with the success fill.
    const check = copyToken.querySelector('[data-icon="inline-start"] [data-state="copied"] svg');
    expect(check).not.toBeNull();
    expect(check?.classList).not.toContain("text-success");
    expect(copyCurl.textContent).toBe("Copy");

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(copyToken.textContent).toBe("Copy");
  });

  it("names the curl and response copy buttons without their responsive text", async () => {
    mocks.copyText.mockResolvedValue(undefined);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("pong")));
    render(<ApiAccessTokenPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Run" }));

    const copyResponse = await screen.findByRole("button", { name: "Copy response" });
    const copyCurl = screen.getByRole("button", { name: "Copy curl command" });
    for (const button of [copyResponse, copyCurl]) {
      fireEvent.click(button);
      await waitFor(() => expect(button.textContent).toBe("Copied!"));
      // The name does not depend on text that is hidden on narrow screens.
      expect(button.getAttribute("aria-label")).toMatch(/^Copy /);
    }
    expect(mocks.copyText).toHaveBeenCalledWith("pong");
    await expectNoA11yViolations();
  });

  it.each(["Copy", "Copy curl command"])(
    "drops the confirmation of %s when a retry fails",
    async (name) => {
      mocks.copyText.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("denied"));
      render(<ApiAccessTokenPanel />);
      const button = screen.getByRole("button", { name });

      fireEvent.click(button);
      await waitFor(() => expect(button.textContent).toBe("Copied!"));
      fireEvent.click(button);
      await waitFor(() => expect(button.textContent).toBe("Copy"));
      expect(mocks.error).toHaveBeenCalledOnce();
    },
  );

  it("reveals the access token in the field and the curl preview together", async () => {
    render(<ApiAccessTokenPanel />);
    const field = screen.getByLabelText("Your Access Token") as HTMLInputElement;
    const toggle = screen.getByRole("button", { name: "Show access token" });

    expect(field.type).toBe("password");
    expect(field.readOnly).toBe(true);
    expect(field.value).toBe(TOKEN);
    expect(curlPreview()).toContain("Bearer <your-token>");

    fireEvent.click(toggle);

    expect(field.type).toBe("text");
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(curlPreview()).toContain(`Bearer ${TOKEN}`);
    await expectNoA11yViolations();
  });

  it("reveals the Cloudflare client secret in the field and the curl preview together", async () => {
    render(<ApiAccessTokenPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Cloudflare" }));

    const secret = screen.getByLabelText("Client Secret") as HTMLInputElement;
    fireEvent.change(secret, { target: { value: "cf-secret-0123456789" } });

    expect(secret.type).toBe("password");
    expect(curlPreview()).toContain("CF-Access-Client-Secret: cf-s...6789");

    fireEvent.click(screen.getByRole("button", { name: "Show client secret" }));

    expect(secret.type).toBe("text");
    expect(curlPreview()).toContain("CF-Access-Client-Secret: cf-secret-0123456789");
    await expectNoA11yViolations();
  });
});
