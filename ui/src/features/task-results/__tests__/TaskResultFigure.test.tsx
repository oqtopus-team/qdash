import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { TaskResultFigure } from "../TaskResultFigure";

const mocks = vi.hoisted(() => ({
  useGetTaskResult: vi.fn(),
}));

vi.mock("@/client/task/task", () => ({ useGetTaskResult: mocks.useGetTaskResult }));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: (props: {
    path?: string[];
    jsonFigurePath?: string[];
    qid: string;
    fit?: boolean;
  }) => (
    <div
      data-testid="task-figure"
      data-path={props.path?.join(",") ?? ""}
      data-json-path={props.jsonFigurePath?.join(",") ?? ""}
      data-qid={props.qid}
      data-fit={String(Boolean(props.fit))}
    />
  ),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("TaskResultFigure", () => {
  it("passes the loaded figure paths and its own props to TaskFigure", () => {
    mocks.useGetTaskResult.mockReturnValue({
      data: { data: { figure_path: ["/a.png", "/b.png"], json_figure_path: ["/a.json"] } },
      isLoading: false,
      error: null,
    });
    render(<TaskResultFigure taskId="task-1" qid="3" fit />);

    expect(mocks.useGetTaskResult).toHaveBeenCalledWith("task-1");
    const figure = screen.getByTestId("task-figure");
    expect(figure.dataset.path).toBe("/a.png,/b.png");
    expect(figure.dataset.jsonPath).toBe("/a.json");
    expect(figure.dataset.qid).toBe("3");
    expect(figure.dataset.fit).toBe("true");
  });

  it("shows a spinner while the task result loads", () => {
    mocks.useGetTaskResult.mockReturnValue({ data: undefined, isLoading: true, error: null });
    render(<TaskResultFigure taskId="task-1" qid="3" />);

    expect(screen.getByLabelText("Loading figure")).toBeInTheDocument();
    expect(screen.queryByTestId("task-figure")).not.toBeInTheDocument();
  });

  it("reports a failed request", () => {
    mocks.useGetTaskResult.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error("Request failed with status code 404"),
    });
    render(<TaskResultFigure taskId="task-1" qid="3" />);

    expect(
      screen.getByText("Error loading figure: Request failed with status code 404"),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("task-figure")).not.toBeInTheDocument();
  });
});
