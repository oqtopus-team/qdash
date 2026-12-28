import { useDebouncer } from "@tanstack/react-pacer";
import { useNavigate } from "@tanstack/react-router";
import { useCallback, useMemo, useRef, useState } from "react";

import {
  criteriaKey,
  readTaskResultsCriteria,
  writeTaskResultsCriteria,
} from "@/features/task-results/browse/browseSearchParams";
import {
  DEFAULT_CRITERIA,
  type TaskResultsCriteria,
} from "@/features/task-results/browse/taskResultsFilter";
import { usePageSearchParams } from "@/features/task-results/usePageSearchParams";

const URL_WRITE_DEBOUNCE_MS = 200;

/** Edits the URL does not show yet. */
interface PendingEdits {
  patch: Partial<TaskResultsCriteria>;
  /** The URL's criteria when the edits were last reconciled with it. */
  base: string;
  /** Criteria written to the URL and not read back yet, oldest first. */
  written: readonly string[];
}

/** The edits left once the URL reads back `key`; another page's or Back's URL drops them all. */
function reconcile(pending: PendingEdits, url: TaskResultsCriteria, key: string) {
  const seen = pending.written.indexOf(key);
  if (seen === -1) return null;
  const patch = { ...pending.patch };
  for (const name of Object.keys(patch) as Array<keyof TaskResultsCriteria>) {
    if (patch[name] === url[name]) delete patch[name];
  }
  if (Object.keys(patch).length === 0) return null;
  return { patch, base: key, written: pending.written.slice(seen + 1) };
}

export interface LiveCriteria {
  /** The criteria to filter by now, typed text included. */
  criteria: TaskResultsCriteria;
  /** Apply a choice and write it to the URL at once. */
  update: (patch: Partial<TaskResultsCriteria>) => void;
  /** Apply typed text now and write it to the URL after a pause. */
  type: (patch: Partial<TaskResultsCriteria>) => void;
  /** Write typed text still waiting for its pause, such as when its input loses focus. */
  flush: () => void;
  clearAll: () => void;
}

/**
 * The URL's filters with edits applied as they are made. Each change filters at once; the URL
 * follows by replacing its history entry, so Back leaves the list instead of undoing keystrokes.
 */
export function useLiveCriteria(): LiveCriteria {
  const navigate = useNavigate();
  const { pathname, searchParams } = usePageSearchParams();
  const urlCriteria = useMemo(() => readTaskResultsCriteria(searchParams), [searchParams]);
  const urlKey = criteriaKey(urlCriteria);
  const [stored, setPending] = useState<PendingEdits | null>(null);

  let pending = stored;
  if (pending && pending.base !== urlKey) {
    // Adjusting state while rendering: React renders again at once, before committing.
    pending = reconcile(pending, urlCriteria, urlKey);
    setPending(pending);
  }

  const patch = pending?.patch;
  const criteria = useMemo(() => ({ ...urlCriteria, ...patch }), [urlCriteria, patch]);

  // Events read the newest render's values, also from a debounced call made in an earlier one.
  // `targetKey` names the criteria the URL shows or is about to show.
  const written = pending?.written ?? [];
  const targetKey = written.length > 0 ? written[written.length - 1] : urlKey;
  const latest = useRef({ criteria, searchParams, urlKey, targetKey });
  latest.current = { criteria, searchParams, urlKey, targetKey };

  const apply = useCallback((edits: Partial<TaskResultsCriteria>) => {
    latest.current = { ...latest.current, criteria: { ...latest.current.criteria, ...edits } };
    const base = latest.current.urlKey;
    setPending((previous) => ({
      patch: { ...previous?.patch, ...edits },
      base: previous?.base ?? base,
      written: previous?.written ?? [],
    }));
  }, []);

  const write = useCallback(() => {
    const { criteria: current, searchParams: params, targetKey: target } = latest.current;
    const key = criteriaKey(current);
    if (key === target) return;
    latest.current = { ...latest.current, targetKey: key };
    setPending((previous) => previous && { ...previous, written: [...previous.written, key] });
    const search = writeTaskResultsCriteria(params, current).toString();
    void navigate({
      href: `${pathname}${search ? `?${search}` : ""}`,
      replace: true,
      resetScroll: false,
    });
  }, [navigate, pathname]);

  const debouncedWrite = useDebouncer(write, { wait: URL_WRITE_DEBOUNCE_MS });

  const update = useCallback(
    (edits: Partial<TaskResultsCriteria>) => {
      debouncedWrite.cancel();
      apply(edits);
      write();
    },
    [apply, debouncedWrite, write],
  );
  const type = useCallback(
    (edits: Partial<TaskResultsCriteria>) => {
      apply(edits);
      debouncedWrite.maybeExecute();
    },
    [apply, debouncedWrite],
  );
  const flush = useCallback(() => debouncedWrite.flush(), [debouncedWrite]);
  const clearAll = useCallback(
    () => update({ ...DEFAULT_CRITERIA, sortOrder: latest.current.criteria.sortOrder }),
    [update],
  );

  return useMemo(
    () => ({ criteria, update, type, flush, clearAll }),
    [criteria, update, type, flush, clearAll],
  );
}
