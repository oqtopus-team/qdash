import { fireEvent, within } from "@testing-library/react";

const MONTH_NAMES = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

function ordinal(day: number): string {
  const teen = day % 100 >= 11 && day % 100 <= 13;
  const suffix =
    !teen && day % 10 >= 1 && day % 10 <= 3 ? ["st", "nd", "rd"][(day % 10) - 1] : "th";
  return `${day}${suffix}`;
}

function monthIndex(caption: string): number {
  const [name, year] = caption.split(" ");
  return Number(year) * 12 + MONTH_NAMES.indexOf(name);
}

/**
 * Opens a `DatePicker` or `DateTimePicker` from its trigger, moves the calendar to the month of
 * `day` (`yyyy-MM-dd`), and clicks that day.
 */
export function pickCalendarDay(trigger: HTMLElement, day: string): void {
  fireEvent.click(trigger);
  // The trigger controls its popover; another dialog, such as a modal, may be open too.
  const popoverId = trigger.getAttribute("aria-controls");
  const dialog = popoverId ? document.getElementById(popoverId) : null;
  if (!dialog) throw new Error("The date picker popover did not open");
  const [year, month, date] = day.split("-").map(Number);
  const target = year * 12 + (month - 1);
  for (let step = 0; step < 600; step += 1) {
    const current = monthIndex(within(dialog).getByRole("grid").getAttribute("aria-label") ?? "");
    if (current === target) break;
    const direction = current < target ? "Next" : "Previous";
    fireEvent.click(within(dialog).getByRole("button", { name: `Go to the ${direction} Month` }));
  }
  const label = new RegExp(`${MONTH_NAMES[month - 1]} ${ordinal(date)}, ${year}`);
  fireEvent.click(within(dialog).getByRole("button", { name: label }));
}
