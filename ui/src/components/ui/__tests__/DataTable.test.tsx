import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { DataTable } from "@/components/ui/DataTable";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/Dialog";
import { expectNoA11yViolations } from "@/test/a11y";

interface TestRow {
  name: string;
  note: string;
  value: number;
}

const rows: TestRow[] = [
  { name: "Alpha", note: "first", value: 1 },
  { name: "Bravo", note: "second", value: 3 },
  { name: "Charlie", note: "hidden match", value: 2 },
];

const columns = [
  { key: "name", label: "Name", sortable: true },
  {
    key: "value",
    label: "Value",
    sortable: true,
    render: (value: number) => `#${value}`,
  },
];

const columnsWithNote = [...columns, { key: "note", label: "Note" }];

function makeRows(count: number): TestRow[] {
  return Array.from({ length: count }, (_, index) => ({
    name: `Row ${index + 1}`,
    note: index % 2 === 0 ? "even" : "odd",
    value: index + 1,
  }));
}

function bodyRows() {
  return within(screen.getByRole("table"))
    .getAllByRole("row")
    .filter((row) => row.closest("tbody"));
}

// An open Radix menu hides the rest of the page from the accessibility tree.
function closeMenu() {
  fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
}

function openColumnsMenu() {
  fireEvent.pointerDown(screen.getByRole("button", { name: /^Columns/ }), {
    button: 0,
    ctrlKey: false,
  });
}

afterEach(cleanup);

describe("DataTable", () => {
  it("sorts descending first through a native header button", () => {
    render(<DataTable title="Results" data={rows} columns={columns} pageSize={10} />);

    const header = screen.getByRole("columnheader", { name: "Value" });
    const sortButton = within(header).getByRole("button", { name: "Value" });
    expect(sortButton.getAttribute("type")).toBe("button");
    expect(header.getAttribute("aria-sort")).toBeNull();

    sortButton.focus();
    expect(document.activeElement).toBe(sortButton);
    fireEvent.click(sortButton);

    expect(within(bodyRows()[0]).getByText("Bravo")).toBeTruthy();
    expect(header.getAttribute("aria-sort")).toBe("descending");

    fireEvent.click(sortButton);
    expect(within(bodyRows()[0]).getByText("Alpha")).toBeTruthy();
    expect(header.getAttribute("aria-sort")).toBe("ascending");
  });

  it("renders non-sortable headers without a button", () => {
    render(<DataTable title="Results" data={rows} columns={columnsWithNote} />);

    const header = screen.getByRole("columnheader", { name: "Note" });
    expect(within(header).queryByRole("button")).toBeNull();
  });

  it("filters only by the configured search column", () => {
    render(<DataTable title="Results" data={rows} columns={columns} searchable searchKey="name" />);

    const search = screen.getByRole("searchbox", { name: "Search Results" });
    fireEvent.change(search, { target: { value: "brav" } });
    expect(screen.getByText("Bravo")).toBeTruthy();
    expect(screen.queryByText("Alpha")).toBeNull();
    expect(screen.getByRole("status").textContent).toBe("Filtered: 1 of 3");

    fireEvent.change(search, { target: { value: "hidden match" } });
    expect(screen.getByText("No results found")).toBeTruthy();
  });

  it("searches every column when no search key is set", () => {
    render(<DataTable title="Results" data={rows} columns={columnsWithNote} searchable />);

    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "hidden" } });

    expect(bodyRows()).toHaveLength(1);
    expect(screen.getByText("Charlie")).toBeTruthy();
  });

  it("limits search to searchKeys", () => {
    render(
      <DataTable
        title="Results"
        data={rows}
        columns={columnsWithNote}
        searchable
        searchKeys={["name", "value"]}
      />,
    );

    const search = screen.getByRole("searchbox");
    fireEvent.change(search, { target: { value: "3" } });
    expect(screen.getByText("Bravo")).toBeTruthy();
    expect(bodyRows()).toHaveLength(1);

    fireEvent.change(search, { target: { value: "hidden" } });
    expect(screen.getByText("No results found")).toBeTruthy();
  });

  it("clears the search with the clear button and Escape", () => {
    render(<DataTable title="Results" data={rows} columns={columns} searchable />);

    const search = screen.getByRole<HTMLInputElement>("searchbox");
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();

    fireEvent.change(search, { target: { value: "alp" } });
    expect(bodyRows()).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(search.value).toBe("");
    expect(document.activeElement).toBe(search);
    expect(bodyRows()).toHaveLength(3);

    fireEvent.change(search, { target: { value: "alp" } });
    fireEvent.keyDown(search, { key: "Escape" });
    expect(search.value).toBe("");
    expect(screen.getByRole("status").textContent).toBe("3 total");
  });

  it("clears the search on the first Escape inside a dialog and closes it on the second", () => {
    function DialogHarness() {
      const [open, setOpen] = useState(true);
      return (
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogContent aria-describedby={undefined}>
            <DialogTitle>Table dialog</DialogTitle>
            <DataTable title="Results" data={rows} columns={columns} searchable />
          </DialogContent>
        </Dialog>
      );
    }
    render(<DialogHarness />);

    const search = screen.getByRole<HTMLInputElement>("searchbox");
    fireEvent.change(search, { target: { value: "alp" } });

    fireEvent.keyDown(search, { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(search.value).toBe("");

    fireEvent.keyDown(search, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("paginates with first, previous, next, and last controls", () => {
    render(<DataTable title="Results" data={makeRows(7)} columns={columns} pageSize={3} />);

    expect(screen.getByText("1–3 of 7")).toBeTruthy();
    expect(screen.getByText("Page 1 of 3")).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "First page" }).disabled).toBe(
      true,
    );
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Previous page" }).disabled).toBe(
      true,
    );

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByText("4–6 of 7")).toBeTruthy();
    expect(screen.getByText("Row 4")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Last page" }));
    expect(screen.getByText("7–7 of 7")).toBeTruthy();
    expect(screen.getByText("Page 3 of 3")).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Next page" }).disabled).toBe(
      true,
    );

    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    expect(screen.getByText("Page 2 of 3")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "First page" }));
    expect(screen.getByText("Row 1")).toBeTruthy();
  });

  it("returns to the first page when the search changes", () => {
    render(
      <DataTable
        title="Results"
        data={makeRows(7)}
        columns={columnsWithNote}
        pageSize={3}
        searchable
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Last page" }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "even" } });

    expect(screen.getByText("1–3 of 4")).toBeTruthy();
    expect(screen.getByText("Page 1 of 2")).toBeTruthy();
  });

  it("offers page sizes that include the initial size and an All option", () => {
    render(
      <DataTable
        title="Results"
        data={makeRows(30)}
        columns={columns}
        pageSize={10}
        pageSizeOptions={[25, 5]}
      />,
    );

    const select = screen.getByRole<HTMLSelectElement>("combobox", { name: "Rows per page" });
    expect(Array.from(select.options, (option) => option.text)).toEqual(["5", "10", "25", "All"]);
    expect(select.value).toBe("10");

    fireEvent.change(select, { target: { value: "25" } });
    expect(screen.getByText("1–25 of 30")).toBeTruthy();
    expect(screen.getByText("Page 1 of 2")).toBeTruthy();

    fireEvent.change(select, { target: { value: select.options[3].value } });
    expect(screen.getByText("1–30 of 30")).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Pagination" })).toBeNull();
    expect(bodyRows()).toHaveLength(30);
  });

  it("hides the page-size selector when every row fits on the smallest page", () => {
    render(<DataTable title="Results" data={rows} columns={columns} pageSize={10} />);

    expect(screen.getByText("1–3 of 3")).toBeTruthy();
    expect(screen.queryByRole("combobox", { name: "Rows per page" })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "Pagination" })).toBeNull();
  });

  it("toggles column visibility but keeps one column visible", () => {
    render(
      <DataTable
        title="Results"
        data={rows}
        columns={[{ ...columns[0], hideable: false }, columns[1]]}
      />,
    );

    openColumnsMenu();
    const nameItem = screen.getByRole("menuitemcheckbox", { name: "Name" });
    const valueItem = screen.getByRole("menuitemcheckbox", { name: "Value" });
    expect(nameItem.getAttribute("data-disabled")).toBe("");
    expect(valueItem.getAttribute("aria-checked")).toBe("true");

    fireEvent.click(valueItem);

    expect(valueItem.getAttribute("aria-checked")).toBe("false");
    closeMenu();
    expect(screen.queryByRole("menu")).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Value" })).toBeNull();
    expect(screen.queryByText("#1")).toBeNull();
    expect(screen.getByRole("button", { name: "Columns, 1 hidden" })).toBeTruthy();

    openColumnsMenu();
    fireEvent.click(screen.getByRole("menuitemcheckbox", { name: "Value" }));
    closeMenu();
    expect(screen.getByRole("columnheader", { name: "Value" })).toBeTruthy();
  });

  it("disables hiding the last visible column", () => {
    render(<DataTable title="Results" data={rows} columns={columns} />);

    openColumnsMenu();
    fireEvent.click(screen.getByRole("menuitemcheckbox", { name: "Value" }));

    expect(
      screen.getByRole("menuitemcheckbox", { name: "Name" }).getAttribute("data-disabled"),
    ).toBe("");
    closeMenu();
    expect(screen.getAllByRole("columnheader")).toHaveLength(1);
  });

  it("shows a hidden column again when the column change would leave none visible", () => {
    const { rerender } = render(<DataTable title="Results" data={rows} columns={columns} />);

    openColumnsMenu();
    fireEvent.click(screen.getByRole("menuitemcheckbox", { name: "Name" }));
    closeMenu();
    expect(screen.queryByRole("columnheader", { name: "Name" })).toBeNull();

    rerender(<DataTable title="Results" data={rows} columns={columns.slice(0, 1)} />);

    expect(screen.getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "Name",
    ]);
    expect(screen.getByText("Alpha")).toBeTruthy();
  });

  it("keeps other hidden columns hidden when an unrelated column is removed", () => {
    const { rerender } = render(
      <DataTable title="Results" data={rows} columns={columnsWithNote} />,
    );

    openColumnsMenu();
    fireEvent.click(screen.getByRole("menuitemcheckbox", { name: "Note" }));
    closeMenu();

    rerender(
      <DataTable title="Results" data={rows} columns={[columnsWithNote[0], columnsWithNote[2]]} />,
    );

    expect(screen.getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "Name",
    ]);
  });

  it("omits the Columns menu when disabled or with one column", () => {
    const { rerender } = render(
      <DataTable title="Results" data={rows} columns={columns} columnVisibilityToggle={false} />,
    );
    expect(screen.queryByRole("button", { name: /^Columns/ })).toBeNull();

    rerender(<DataTable title="Results" data={rows} columns={columns.slice(0, 1)} />);
    expect(screen.queryByRole("button", { name: /^Columns/ })).toBeNull();
  });

  it("virtualizes rows automatically above the threshold", () => {
    const data = makeRows(500);
    const { container } = render(
      <DataTable title="Results" data={data} columns={columns} pageSize={500} />,
    );

    const scroller = container.querySelector("[data-virtualized]");
    expect(scroller).not.toBeNull();
    const rendered = bodyRows();
    expect(rendered.length).toBeGreaterThan(0);
    expect(rendered.length).toBeLessThan(data.length);
    expect(rendered[0].getAttribute("aria-rowindex")).toBe("2");
    expect(screen.getByRole("table").getAttribute("aria-rowcount")).toBe("501");
    expect(screen.getByRole("columnheader", { name: "Name" })).toBeTruthy();
  });

  it("offsets virtualized aria-rowindex by the current page", () => {
    render(<DataTable title="Results" data={makeRows(500)} columns={columns} pageSize={250} />);

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));

    const firstRow = bodyRows()[0];
    expect(within(firstRow).getByText("Row 251")).toBeTruthy();
    expect(firstRow.getAttribute("aria-rowindex")).toBe("252");
    expect(screen.getByRole("table").getAttribute("aria-rowcount")).toBe("501");
  });

  it("renders every row when virtualization is off or below the threshold", () => {
    const { container, rerender } = render(
      <DataTable title="Results" data={makeRows(150)} columns={columns} pageSize={150} />,
    );
    expect(container.querySelector("[data-virtualized]")).not.toBeNull();

    rerender(
      <DataTable
        title="Results"
        data={makeRows(150)}
        columns={columns}
        pageSize={150}
        virtualize={false}
      />,
    );
    expect(container.querySelector("[data-virtualized]")).toBeNull();
    expect(bodyRows()).toHaveLength(150);
  });

  it("renders custom cells without hiding zero values", () => {
    const zeroRows = [{ name: "Zero", note: "", value: 0 }];
    render(<DataTable title="Results" data={zeroRows} columns={columns} />);

    expect(screen.getByText("#0")).toBeTruthy();
  });

  it("has no blocking accessibility violations", async () => {
    const { container } = render(
      <DataTable title="Results" data={makeRows(40)} columns={columns} pageSize={10} searchable />,
    );
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "Row" } });

    await expectNoA11yViolations(container);
  });

  it("has no blocking accessibility violations when virtualized", async () => {
    const { container } = render(
      <DataTable title="Results" data={makeRows(200)} columns={columns} pageSize={200} />,
    );

    await expectNoA11yViolations(container);
  });
});
