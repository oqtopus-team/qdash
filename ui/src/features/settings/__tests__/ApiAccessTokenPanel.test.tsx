import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ApiAccessTokenPanel } from "@/features/settings/ApiAccessTokenPanel";
import { expectNoA11yViolations } from "@/test/a11y";

const TOKEN = "token-abcdef-123456";

vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ accessToken: TOKEN }) }));
vi.mock("@/contexts/ProjectContext", () => ({ useProject: () => ({ projectId: "proj-1" }) }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: vi.fn() }) }));

function curlPreview() {
  return document.querySelector(".mockup-code")?.textContent ?? "";
}

describe("ApiAccessTokenPanel", () => {
  afterEach(cleanup);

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
