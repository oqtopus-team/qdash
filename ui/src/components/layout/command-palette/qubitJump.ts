import { sortChipsByDefaultPriority } from "@/lib/utils/chips";
import type { ChipResponse } from "@/schemas";

/**
 * Matches a qubit typed into the palette: `5`, `05`, `q5`, `Q05`, `qubit 5`, or `qubit05`.
 * QDash qubit IDs are unpadded indices, so leading zeros are dropped.
 */
const QUBIT_QUERY = /^(?:q(?:ubit)?\s*)?(\d{1,4})$/i;

/** The qubit ID the search names, or null when the search is not a qubit. */
export function parseQubitQuery(search: string): string | null {
  const match = QUBIT_QUERY.exec(search.trim());
  return match ? String(Number(match[1])) : null;
}

/** The chip a chip-specific route names, such as `/chip/{chipId}/qubit/{qubitId}`. */
function chipIdFromPath(pathname: string): string | null {
  const match = /^\/(?:chip|execution)\/([^/]+)\//.exec(pathname);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return match[1];
  }
}

/**
 * The chip the user is working on: the first of the route's chip and the `chip` URL parameter
 * that the project has, otherwise the chip the Chip page opens by default.
 */
export function resolveActiveChip(
  chips: readonly ChipResponse[],
  pathname: string,
  urlChipId: string | null,
): ChipResponse | null {
  for (const requested of [chipIdFromPath(pathname), urlChipId]) {
    const named = requested ? chips.find((chip) => chip.chip_id === requested) : undefined;
    if (named) return named;
  }
  return sortChipsByDefaultPriority(chips)[0] ?? null;
}

/** False only when the chip reports a qubit count, zero included, and the qubit is past it. */
export function chipHasQubit(chip: ChipResponse, qubitId: string): boolean {
  const count = chip.qubit_count ?? chip.size;
  return count == null || Number(qubitId) < count;
}

export function qubitHref(chipId: string, qubitId: string): string {
  return `/chip/${encodeURIComponent(chipId)}/qubit/${encodeURIComponent(qubitId)}`;
}
