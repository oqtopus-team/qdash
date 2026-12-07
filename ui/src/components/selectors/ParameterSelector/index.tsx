"use client";

import { useMemo } from "react";

import { Combobox } from "@/components/ui/Combobox";

interface ParameterSelectorProps {
  parameters: string[];
  selectedParameter: string;
  onParameterSelect: (parameter: string) => void;
  disabled?: boolean;
}

export function ParameterSelector({
  parameters,
  selectedParameter,
  onParameterSelect,
  disabled = false,
}: ParameterSelectorProps) {
  const options = useMemo(
    () => parameters.map((param) => ({ value: param, label: param })),
    [parameters],
  );

  return (
    <Combobox
      options={options}
      value={selectedParameter || null}
      onValueChange={(parameter) => onParameterSelect(parameter ?? "")}
      placeholder="Select parameter"
      disabled={disabled}
      aria-label="Parameter"
    />
  );
}
