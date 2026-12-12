import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { lazyComponent } from "@/lib/lazyComponent";

function Greeting({ name }: { name: string }) {
  return <p>Hello {name}</p>;
}

afterEach(cleanup);

describe("lazyComponent", () => {
  it("shows the fallback while the module loads, then the component with its props", async () => {
    const LazyGreeting = lazyComponent(
      async () => ({ default: Greeting }),
      <span role="status">Loading</span>,
    );
    render(<LazyGreeting name="Ada" />);

    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    expect(await screen.findByText("Hello Ada")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });
});
