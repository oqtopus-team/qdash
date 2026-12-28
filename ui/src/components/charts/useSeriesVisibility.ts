import { useCallback, useState } from "react";

/**
 * Tracks which series a legend has hidden. The state follows the series ID, so it survives new
 * data for the same series.
 */
export function useSeriesVisibility(series: readonly { id: string }[]) {
  const [hiddenIds, setHiddenIds] = useState<ReadonlySet<string>>(new Set());

  const toggle = useCallback(
    (id: string) =>
      setHiddenIds((current) => {
        const next = new Set(current);
        if (!next.delete(id)) next.add(id);
        return next;
      }),
    [],
  );

  /** Shows only this series, or every series when it is already the only one shown. */
  const isolate = useCallback(
    (id: string) =>
      setHiddenIds((current) => {
        const others = series.filter((item) => item.id !== id).map((item) => item.id);
        const isIsolated = !current.has(id) && others.every((other) => current.has(other));
        return new Set(isIsolated ? [] : others);
      }),
    [series],
  );

  return { hiddenIds, toggle, isolate };
}
