import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

const { autoAnimateMock, destroyMock } = vi.hoisted(() => {
  const destroy = vi.fn();
  return { destroyMock: destroy, autoAnimateMock: vi.fn(() => ({ destroy })) };
});

vi.mock("@formkit/auto-animate", () => ({ default: autoAnimateMock }));

import { AUTO_ANIMATE_OPTIONS, useAutoAnimate } from "@/hooks/useAutoAnimate";

function List({ items }: { items: string[] }) {
  const ref = useAutoAnimate<HTMLUListElement>();
  return (
    <ul ref={ref} data-testid="list">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}

function mockReducedMotion(reduce: boolean) {
  vi.spyOn(window, "matchMedia").mockImplementation(
    (query: string) =>
      ({
        matches: reduce && query === "(prefers-reduced-motion: reduce)",
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }) satisfies MediaQueryList,
  );
}

beforeEach(() => {
  autoAnimateMock.mockClear();
  destroyMock.mockClear();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("useAutoAnimate", () => {
  it("animates the element with the shared timing and destroys it on unmount", () => {
    mockReducedMotion(false);
    const { getByTestId, rerender, unmount } = render(<List items={["a"]} />);

    expect(autoAnimateMock).toHaveBeenCalledTimes(1);
    expect(autoAnimateMock).toHaveBeenCalledWith(getByTestId("list"), AUTO_ANIMATE_OPTIONS);
    expect(AUTO_ANIMATE_OPTIONS).toEqual({
      duration: 180,
      easing: "cubic-bezier(0.22, 1, 0.36, 1)",
    });

    rerender(<List items={["a", "b"]} />);
    expect(autoAnimateMock).toHaveBeenCalledTimes(1);

    unmount();
    expect(destroyMock).toHaveBeenCalledTimes(1);
  });

  it("leaves the element untouched when the user prefers reduced motion", () => {
    mockReducedMotion(true);
    render(<List items={["a", "b"]} />);

    expect(autoAnimateMock).not.toHaveBeenCalled();
  });
});
