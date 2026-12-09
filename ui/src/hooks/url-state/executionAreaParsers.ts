import {
  createParser,
  parseAsBoolean,
  parseAsInteger,
  parseAsString,
  parseAsStringLiteral,
} from "nuqs";

import {
  SESSION_ORIGIN_FILTERS,
  SESSION_RETURN_VIEWS,
  SESSION_STATUS_FILTERS,
  isExecutionDay,
} from "@/lib/executionArea";

/** A picked day of the Executions list; any other value reads as no day (the latest runs). */
const parseAsExecutionDay = createParser({
  parse: (value: string) => (isExecutionDay(value) ? value : null),
  serialize: (value: string) => value,
});

/**
 * The Executions list's own view, as its URL holds it: a picked day (`date`, absent for the
 * latest runs), the flat list instead of grouped sessions (`flat=true`), and the page. An
 * absent or invalid value reads as the default, so an old link opens the grouped latest runs.
 */
export const executionViewParsers = {
  date: parseAsExecutionDay,
  flat: parseAsBoolean.withDefault(false),
  page: parseAsInteger.withDefault(1),
};

/** The calibration session list's filters, as its URL holds them. */
export const sessionListParsers = {
  status: parseAsStringLiteral(SESSION_STATUS_FILTERS).withDefault("all"),
  origin: parseAsStringLiteral(SESSION_ORIGIN_FILTERS).withDefault("all"),
  mine: parseAsBoolean.withDefault(false),
  chip: parseAsString,
  page: parseAsInteger.withDefault(1),
};

/**
 * What a calibration session page reads to link back: the list it came from and that list's
 * filters. A page opened without them (a bookmark, a chat or SDK link) links to the plain
 * session list. `page` is the page of whichever list `from` names; `date` and `flat` belong to
 * the Executions list only.
 */
export const sessionReturnParsers = {
  ...sessionListParsers,
  date: executionViewParsers.date,
  flat: executionViewParsers.flat,
  from: parseAsStringLiteral(SESSION_RETURN_VIEWS).withDefault("sessions"),
};
