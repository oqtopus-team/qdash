/** One MUX group from the chip's topology definition. */
export interface MuxQubitGroup {
  muxId: number;
  qids: readonly number[];
}

/**
 * The qubits a filter string names, as a predicate over recorded qid strings, or null for an
 * empty filter. Tokens are separated by commas or spaces and combined with "or":
 *
 * - one qubit: `12`, `Q12`, `q0`
 * - a range of qubits: `0-15`, `Q0-Q63`
 * - a MUX or a range of MUXes (resolved from the chip topology's `muxGroups`): `mux0`, `mux:2`, `m0-3`
 * - anything else matches a qid that contains it, so `0-1` also finds the coupling `0-1`
 */
export function buildQubitFilterPredicate(
  rawQuery: string,
  muxGroups: readonly MuxQubitGroup[] = [],
): ((qid: string) => boolean) | null {
  const tokens = rawQuery
    .toLowerCase()
    .split(/[\s,]+/)
    .filter(Boolean);
  if (tokens.length === 0) return null;

  const ranges: [number, number][] = [];
  const muxMatchedQids = new Set<number>();
  const exactLiterals = new Set<string>();
  const substringLiterals = new Set<string>();

  for (const token of tokens) {
    const mux = muxGroups.length > 0 ? /^(?:mux:?|m)(\d+)(?:-(\d+))?$/.exec(token) : null;
    if (mux) {
      const low = Math.min(Number(mux[1]), mux[2] === undefined ? Number(mux[1]) : Number(mux[2]));
      const high = Math.max(Number(mux[1]), mux[2] === undefined ? Number(mux[1]) : Number(mux[2]));
      for (const group of muxGroups) {
        if (group.muxId >= low && group.muxId <= high) {
          for (const qid of group.qids) muxMatchedQids.add(qid);
        }
      }
      continue;
    }
    const range = /^q?(\d+)-q?(\d+)$/.exec(token);
    if (range) {
      const from = Number(range[1]);
      const to = Number(range[2]);
      ranges.push([Math.min(from, to), Math.max(from, to)]);
      // A coupling is recorded as `0-1`; match it exactly so `0-1` never matches `10-11`.
      exactLiterals.add(token);
      continue;
    }
    const single = /^q?(\d+)$/.exec(token);
    if (single) {
      const qubit = Number(single[1]);
      ranges.push([qubit, qubit]);
      continue;
    }
    substringLiterals.add(token);
  }

  return (qid: string) => {
    const lower = qid.toLowerCase();
    if (exactLiterals.has(lower)) return true;
    const numeric = qid === "" ? NaN : Number(qid);
    if (Number.isInteger(numeric)) {
      if (muxMatchedQids.has(numeric)) return true;
      if (ranges.some(([from, to]) => numeric >= from && numeric <= to)) return true;
    }
    for (const literal of substringLiterals) {
      if (lower.includes(literal)) return true;
    }
    return false;
  };
}
