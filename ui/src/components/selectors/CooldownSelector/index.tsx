"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { useListCooldowns } from "@/client/cooldown/cooldown";
import { Combobox } from "@/components/ui/Combobox";
import type { SelectOption } from "@/components/ui/selectOptions";
import type { CooldownResponse } from "@/schemas";

interface CooldownSelectorProps {
  /** Restrict to cool-downs that contain this chip. Required. */
  chipId: string;
  /** Currently selected cool-down id, if any. */
  selectedCooldownId?: string | null;
  /** Called with the picked cool-down. */
  onPick: (cooldown: CooldownResponse) => void;
  /** Automatically pick the active cool-down when no value is selected. */
  autoPickActive?: boolean;
  placeholder?: string;
}

const DEFAULT_PLACEHOLDER = "Filter by cool-down…";

/**
 * Picks one of the chip's cool-downs and emits the full record. Matches
 * ChipSelector's combobox look. Callers decide how to apply the choice
 * (set a date range, jump to a date, set ``cooldown_id`` filter, etc.).
 */
export function CooldownSelector({
  chipId,
  selectedCooldownId,
  onPick,
  autoPickActive = true,
  placeholder = DEFAULT_PLACEHOLDER,
}: CooldownSelectorProps) {
  const { data, isLoading, isError } = useListCooldowns(
    { chip_id: chipId || undefined },
    { query: { enabled: !!chipId, staleTime: 30_000 } },
  );
  const cooldowns = useMemo(() => data?.data?.cooldowns ?? [], [data?.data?.cooldowns]);

  const options = useMemo<SelectOption[]>(
    () =>
      cooldowns.map((c) => ({
        value: c.cooldown_id,
        label: `${c.cooldown_id}${c.ended_at ? "" : " (active)"}`,
      })),
    [cooldowns],
  );

  const isControlled = selectedCooldownId !== undefined;
  const [internalSelectedCooldownId, setInternalSelectedCooldownId] = useState<string | null>(null);
  const effectiveSelectedCooldownId = isControlled
    ? selectedCooldownId
    : internalSelectedCooldownId;
  const autoPickedKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (!isControlled) setInternalSelectedCooldownId(null);
    autoPickedKeyRef.current = null;
  }, [chipId, isControlled]);

  useEffect(() => {
    if (!chipId || !autoPickActive) return;
    if (effectiveSelectedCooldownId) {
      autoPickedKeyRef.current = chipId + ":" + effectiveSelectedCooldownId;
      return;
    }

    const activeCooldown = cooldowns.find((cooldown) => !cooldown.ended_at);
    if (!activeCooldown) return;

    const autoPickKey = chipId + ":" + activeCooldown.cooldown_id;
    if (autoPickedKeyRef.current === autoPickKey) return;

    autoPickedKeyRef.current = autoPickKey;
    if (!isControlled) setInternalSelectedCooldownId(activeCooldown.cooldown_id);
    onPick(activeCooldown);
  }, [autoPickActive, chipId, cooldowns, effectiveSelectedCooldownId, isControlled, onPick]);

  if (!chipId) return null;
  if (isLoading) {
    return (
      <div className="w-full animate-pulse">
        <div className="h-[38px] bg-base-300 rounded"></div>
      </div>
    );
  }
  if (isError) {
    return <div className="text-error text-sm">Failed to load cool-downs</div>;
  }
  if (options.length === 0) return null;

  const handleChange = (cooldownId: string | null) => {
    if (!cooldownId) return;
    const cd = cooldowns.find((c) => c.cooldown_id === cooldownId);
    if (!cd) return;
    if (!isControlled) setInternalSelectedCooldownId(cd.cooldown_id);
    onPick(cd);
  };

  return (
    <div className="cooldown-selector-control">
      <Combobox
        options={options}
        value={effectiveSelectedCooldownId ?? null}
        onValueChange={handleChange}
        placeholder={placeholder}
        aria-label="Cool-down"
      />
    </div>
  );
}
