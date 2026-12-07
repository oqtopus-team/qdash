"use client";

import { useMemo } from "react";

import { Combobox } from "@/components/ui/Combobox";
import type { Tag } from "@/schemas/tag";

interface TagSelectorProps {
  tags: Tag[];
  selectedTag: string;
  onTagSelect: (tagId: string) => void;
  disabled?: boolean;
}

export function TagSelector({
  tags,
  selectedTag,
  onTagSelect,
  disabled = false,
}: TagSelectorProps) {
  const options = useMemo(() => tags.map((tag) => ({ value: tag.name, label: tag.name })), [tags]);

  return (
    <Combobox
      clearable
      options={options}
      value={selectedTag || null}
      onValueChange={(tag) => onTagSelect(tag ?? "")}
      placeholder="Select tag"
      disabled={disabled}
      aria-label="Tag"
    />
  );
}
