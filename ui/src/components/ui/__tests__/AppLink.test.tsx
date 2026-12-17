import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { AppLink } from "@/components/ui/AppLink";
import { renderWithRouter } from "@/test/router";

afterEach(cleanup);

describe("AppLink", () => {
  it("renders the href it was given, with its query string and hash", () => {
    renderWithRouter(<AppLink href="/execution/c1/e1?view=dag&qids=0,1#log">Run</AppLink>);

    expect(screen.getByRole("link", { name: "Run" }).getAttribute("href")).toBe(
      "/execution/c1/e1?view=dag&qids=0,1#log",
    );
  });

  it("navigates in the app on a plain click", () => {
    const { navigate } = renderWithRouter(<AppLink href="/chip?tab=qubits">Chips</AppLink>);

    fireEvent.click(screen.getByRole("link", { name: "Chips" }));

    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ to: "/chip", search: { tab: "qubits" } }),
    );
  });

  it("marks only a link to exactly the current URL as the current page, without a class", () => {
    renderWithRouter(
      <>
        <AppLink href="/chip?tab=qubits">Qubits</AppLink>
        <AppLink href="/chip">Chips</AppLink>
        <AppLink href="/">Home</AppLink>
      </>,
      { url: "/chip?tab=qubits" },
    );

    const current = screen.getByRole("link", { name: "Qubits" });
    expect(current.getAttribute("aria-current")).toBe("page");
    expect(current.className).toBe("");
    expect(screen.getByRole("link", { name: "Chips" }).hasAttribute("aria-current")).toBe(false);
    expect(screen.getByRole("link", { name: "Home" }).hasAttribute("aria-current")).toBe(false);
  });

  it("leaves an external URL to the browser", () => {
    const { navigate } = renderWithRouter(
      <AppLink href="https://github.com/oqtopus-team/qdash">GitHub</AppLink>,
    );
    const link = screen.getByRole("link", { name: "GitHub" });

    expect(link.getAttribute("href")).toBe("https://github.com/oqtopus-team/qdash");
    fireEvent.click(link);
    expect(navigate).not.toHaveBeenCalled();
  });
});
