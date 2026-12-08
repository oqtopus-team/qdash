"use client";

import { Atom } from "lucide-react";
import { useSearchParams } from "@/hooks/url-state/useSearchParams";

import { useListChips } from "@/client/chip/chip";
import { CommandGroup } from "@/components/ui/Command";

import { PaletteItem, type PaletteActions } from "./PaletteItem";
import { chipHasQubit, qubitHref, resolveActiveChip } from "./qubitJump";

interface QubitJumpGroupProps {
  qubitId: string;
  /** The raw search text, kept as a keyword so cmdk's filter keeps `05` for qubit `5`. */
  search: string;
  pathname: string;
  actions: PaletteActions;
}

/**
 * Opens the typed qubit on the active chip. It mounts only while the search reads as a qubit, so
 * the chip list is not fetched for other searches, and it shows nothing until a chip is known.
 */
export function QubitJumpGroup({ qubitId, search, pathname, actions }: QubitJumpGroupProps) {
  const searchParams = useSearchParams();
  const { data } = useListChips({ query: { staleTime: 60_000 } });
  const chip = resolveActiveChip(data?.data.chips ?? [], pathname, searchParams.get("chip"));
  if (!chip || !chipHasQubit(chip, qubitId)) return null;

  return (
    <CommandGroup heading="Jump to qubit">
      <PaletteItem
        // cmdk reads keywords only when an item registers, so the key follows the search.
        key={`${chip.chip_id}:${qubitId}:${search}`}
        value={`qubit Q${qubitId} ${chip.chip_id} ${search}`}
        keywords={[search, chip.chip_id]}
        icon={Atom}
        label={`Open qubit Q${qubitId}`}
        hint={chip.chip_id}
        onSelect={() => actions.openHref(qubitHref(chip.chip_id, qubitId))}
      />
    </CommandGroup>
  );
}
