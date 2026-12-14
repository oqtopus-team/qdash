import { useState, useMemo, useCallback, useEffect } from "react";

import {
  useCompareSeedValues,
  useDeleteCalibrationParameter,
  useImportSeedParameters,
} from "@/client/calibration/calibration";
import { useListChipQubits, useListChips } from "@/client/chip/chip";
import type { SeedImportSource } from "@/schemas";

import {
  calibrationValue,
  normalizeImportValue,
  parseImportValue,
  proposedUnit,
  seedValueMatches,
  type CompareData,
  type DeleteTarget,
  type ImportEntry,
  type ImportMode,
  type ParameterData,
  type QubitListData,
  type SeedStatusFilter,
  type SeedViewMode,
} from "./seedParameters";

export function useSeedParameters() {
  const [selectedChip, setSelectedChip] = useState<string>("");
  const [viewMode, setViewMode] = useState<SeedViewMode>("database");
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<SeedStatusFilter>("all");
  const [expandedParams, setExpandedParams] = useState<Set<string>>(new Set());
  const [selectedQubits, setSelectedQubits] = useState<Record<string, Set<string>>>({});
  const [editedValues, setEditedValues] = useState<Record<string, Record<string, string>>>({});
  const [editingCell, setEditingCell] = useState<string | null>(null);
  const [editingDraft, setEditingDraft] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null);
  const [confirmDialog, setConfirmDialog] = useState<{
    open: boolean;
    mode: ImportMode;
    entries: ImportEntry[];
  }>({ open: false, mode: "all", entries: [] });

  const { data: chipsResponse } = useListChips();

  useEffect(() => {
    if (selectedChip || !chipsResponse?.data?.chips?.length) return;
    const [defaultChip] = [...chipsResponse.data.chips].sort((a, b) => {
      const statusA = a.activity_status === "inactive" ? 1 : 0;
      const statusB = b.activity_status === "inactive" ? 1 : 0;
      if (statusA !== statusB) return statusA - statusB;
      const dateA = a.installed_at ? new Date(a.installed_at).getTime() : 0;
      const dateB = b.installed_at ? new Date(b.installed_at).getTime() : 0;
      return dateB - dateA;
    });
    setSelectedChip(defaultChip.chip_id);
  }, [chipsResponse, selectedChip]);

  // Fetch comparison data
  const {
    data: compareData,
    isLoading,
    isError,
    refetch,
    isRefetching,
  } = useCompareSeedValues(selectedChip, undefined, {
    query: {
      enabled: !!selectedChip,
      staleTime: 30000,
    },
  });

  const comparison = compareData?.data as CompareData | undefined;
  const {
    data: qubitsResponse,
    isLoading: isLoadingQubits,
    isError: isQubitListError,
    isRefetching: isRefetchingQubits,
    refetch: refetchQubits,
  } = useListChipQubits(
    selectedChip,
    { limit: 256 },
    {
      query: { enabled: !!selectedChip, staleTime: 30000 },
    },
  );
  const qubitList = qubitsResponse?.data as QubitListData | undefined;

  const data = useMemo<CompareData | undefined>(() => {
    if (!qubitList) return undefined;
    const parameters: Record<string, ParameterData> = {};

    qubitList?.qubits.forEach((qubit) => {
      Object.entries(qubit.data ?? {}).forEach(([parameterName, raw]) => {
        const current = calibrationValue(raw);
        if (!current) return;
        // The database view has no YAML unit; each value carries its own stored unit.
        const parameter = (parameters[parameterName] ??= { unit: "", qubits: {} });
        parameter.qubits[qubit.qid] = {
          yaml_value: null,
          qdash_value: current.value,
          qdash_unit: current.unit,
          status: "same",
        };
      });
    });

    return { chip_id: selectedChip, parameters };
  }, [qubitList, selectedChip]);

  const importParameters = useMemo(() => {
    const parameters: Record<string, ParameterData> = structuredClone(comparison?.parameters ?? {});

    qubitList?.qubits.forEach((qubit) => {
      Object.entries(qubit.data ?? {}).forEach(([parameterName, raw]) => {
        const parameter = parameters[parameterName];
        if (!parameter) return;
        const current = calibrationValue(raw);
        if (!current) return;
        // `parameter.unit` stays the YAML unit: it labels the YAML values that are imported.
        const existing = parameter.qubits[qubit.qid];
        const status =
          existing?.yaml_value !== null && existing?.yaml_value !== undefined
            ? seedValueMatches(existing.yaml_value, parameter.unit, current.value, current.unit)
              ? "same"
              : "different"
            : "same";
        parameter.qubits[qubit.qid] = {
          ...existing,
          yaml_value: existing?.yaml_value ?? null,
          qdash_value: current.value,
          qdash_unit: current.unit,
          status,
        };
      });
    });

    return parameters;
  }, [comparison, qubitList]);

  // Import mutation
  const importMutation = useImportSeedParameters();
  const deleteMutation = useDeleteCalibrationParameter();

  // Get counts for display
  const counts = useMemo(() => {
    if (!data) return { new: 0, different: 0, same: 0, total: 0 };

    let newCount = 0;
    let diffCount = 0;
    let sameCount = 0;

    Object.values(importParameters).forEach((param) => {
      Object.values(param.qubits).forEach((qubit) => {
        if (qubit.status === "new") newCount++;
        else if (qubit.status === "different") diffCount++;
        else sameCount++;
      });
    });

    return {
      new: newCount,
      different: diffCount,
      same: sameCount,
      total: newCount + diffCount + sameCount,
    };
  }, [data, importParameters]);

  // Toggle parameter expansion
  const toggleParam = useCallback((paramName: string) => {
    setExpandedParams((prev) => {
      const next = new Set(prev);
      if (next.has(paramName)) {
        next.delete(paramName);
      } else {
        next.add(paramName);
      }
      return next;
    });
  }, []);

  // Toggle qubit selection
  const toggleQubit = useCallback((paramName: string, qid: string) => {
    setSelectedQubits((prev) => {
      const paramSet = new Set(prev[paramName] || []);
      if (paramSet.has(qid)) {
        paramSet.delete(qid);
      } else {
        paramSet.add(qid);
      }
      return { ...prev, [paramName]: paramSet };
    });
  }, []);

  const setEditedValue = useCallback(
    (paramName: string, qid: string, raw: string, yamlValue: number | string | null) => {
      setEditedValues((previous) => {
        const parameterEdits = { ...(previous[paramName] ?? {}) };
        if (raw === String(yamlValue ?? "")) {
          delete parameterEdits[qid];
        } else {
          parameterEdits[qid] = raw;
        }
        return { ...previous, [paramName]: parameterEdits };
      });
      setSelectedQubits((previous) => ({
        ...previous,
        [paramName]: new Set(previous[paramName] ?? []).add(qid),
      }));
    },
    [],
  );

  const resetEditedValue = useCallback((paramName: string, qid: string, deselect: boolean) => {
    setEditedValues((previous) => {
      const parameterEdits = { ...(previous[paramName] ?? {}) };
      delete parameterEdits[qid];
      return { ...previous, [paramName]: parameterEdits };
    });
    if (deselect) {
      setSelectedQubits((previous) => {
        const parameterSelection = new Set(previous[paramName] ?? []);
        parameterSelection.delete(qid);
        return { ...previous, [paramName]: parameterSelection };
      });
    }
    setEditingCell(null);
  }, []);

  // Select all changed or manually edited values in a parameter.
  const selectAllInParam = useCallback(
    (paramName: string, paramData: ParameterData) => {
      const parameterEdits = editedValues[paramName] ?? {};
      const qidsToSelect = Object.entries(paramData.qubits)
        .filter(([qid, qubit]) => qubit.status !== "same" || parameterEdits[qid] !== undefined)
        .map(([qid]) => qid);
      setSelectedQubits((prev) => ({
        ...prev,
        [paramName]: new Set(qidsToSelect),
      }));
    },
    [editedValues],
  );

  // Clear selection for a parameter
  const clearParamSelection = useCallback((paramName: string) => {
    setSelectedQubits((prev) => ({
      ...prev,
      [paramName]: new Set(),
    }));
  }, []);

  // Get total selected count
  const selectedCount = useMemo(() => {
    return Object.values(selectedQubits).reduce((sum, set) => sum + set.size, 0);
  }, [selectedQubits]);

  const editedCount = useMemo(
    () => Object.values(editedValues).reduce((sum, values) => sum + Object.keys(values).length, 0),
    [editedValues],
  );

  const visibleParameters = useMemo(() => {
    if (!data?.parameters) return [];
    const normalizedQuery = searchQuery.trim().toLowerCase();
    const parameters = viewMode === "import" ? importParameters : data.parameters;

    return Object.entries(parameters)
      .filter(([paramName]) => paramName.toLowerCase().includes(normalizedQuery))
      .map(([paramName, paramData]) => {
        const qubits = Object.fromEntries(
          Object.entries(paramData.qubits).filter(([qid, qubit]) => {
            if (viewMode === "database") return true;
            if (statusFilter === "all") return true;
            if (statusFilter === "changes") {
              return qubit.status !== "same" || editedValues[paramName]?.[qid] !== undefined;
            }
            return qubit.status === statusFilter;
          }),
        );
        return [paramName, { ...paramData, qubits }] as const;
      })
      .filter(([, paramData]) => Object.keys(paramData.qubits).length > 0);
  }, [data, editedValues, importParameters, searchQuery, statusFilter, viewMode]);

  const handleChipSelect = useCallback((chipId: string) => {
    setSelectedChip(chipId);
    setExpandedParams(new Set());
    setSelectedQubits({});
    setEditedValues({});
    setEditingCell(null);
    setEditingDraft("");
    setSearchQuery("");
    setStatusFilter("all");
  }, []);

  const handleViewChange = useCallback((mode: SeedViewMode) => {
    setViewMode(mode);
    setExpandedParams(new Set());
    setSelectedQubits({});
    setEditedValues({});
    setEditingCell(null);
    setEditingDraft("");
    setSearchQuery("");
    setStatusFilter("all");
  }, []);

  const handleRefresh = useCallback(async () => {
    if (viewMode === "database") {
      await refetchQubits();
      return;
    }
    await Promise.all([refetch(), refetchQubits()]);
  }, [refetch, refetchQubits, viewMode]);

  const collectImportEntries = useCallback(
    (mode: ImportMode) => {
      const entries: ImportEntry[] = [];
      Object.entries(importParameters).forEach(([paramName, paramData]) => {
        Object.entries(paramData.qubits).forEach(([qid, qubitData]) => {
          const editedRaw = editedValues[paramName]?.[qid];
          const edited = editedRaw !== undefined;
          if (!edited && qubitData.status === "same") return;
          if (mode === "selected") {
            const paramSelected = selectedQubits[paramName];
            if (!paramSelected || !paramSelected.has(qid)) return;
          }
          const value = edited
            ? parseImportValue(editedRaw)
            : normalizeImportValue(qubitData.yaml_value);
          if (value === null) return;
          entries.push({
            parameterName: paramName,
            qid,
            value,
            yamlValue: qubitData.yaml_value,
            currentValue: qubitData.qdash_value,
            currentUnit: qubitData.qdash_unit ?? "",
            unit: proposedUnit(qubitData, paramData.unit),
            edited,
          });
        });
      });
      return entries;
    },
    [editedValues, importParameters, selectedQubits],
  );

  // Execute import (called after confirmation or directly if no overwrites)
  const executeImport = useCallback(
    (mode: ImportMode) => {
      if (!selectedChip) return;

      const entries = collectImportEntries(mode);
      if (entries.length === 0) return;

      // Build manual_data for import
      const manualData: Record<
        string,
        Record<string, { value: number | string; unit: string }>
      > = {};

      entries.forEach((entry) => {
        if (!manualData[entry.parameterName]) manualData[entry.parameterName] = {};
        manualData[entry.parameterName][entry.qid] = {
          value: entry.value,
          unit: entry.unit,
        };
      });

      importMutation.mutate(
        {
          data: {
            chip_id: selectedChip,
            source: "manual" as SeedImportSource,
            manual_data: manualData,
          },
        },
        {
          onSuccess: async () => {
            // Clear selections and refetch
            setSelectedQubits({});
            setEditedValues({});
            setEditingCell(null);
            setEditingDraft("");
            setConfirmDialog({ open: false, mode: "all", entries: [] });
            await Promise.all([refetch(), refetchQubits()]);
          },
        },
      );
    },
    [selectedChip, collectImportEntries, importMutation, refetch, refetchQubits],
  );

  // Request import (shows confirmation if there are overwrites)
  const requestImport = useCallback(
    (mode: ImportMode) => {
      const entries = collectImportEntries(mode);
      if (entries.length > 0) setConfirmDialog({ open: true, mode, entries });
    },
    [collectImportEntries],
  );

  // Handle confirmation dialog actions
  const handleConfirmImport = useCallback(() => {
    executeImport(confirmDialog.mode);
  }, [confirmDialog.mode, executeImport]);

  const handleCancelImport = useCallback(() => {
    setConfirmDialog({ open: false, mode: "all", entries: [] });
  }, []);

  const handleConfirmDelete = useCallback(() => {
    if (!selectedChip || !deleteTarget) return;
    deleteMutation.mutate(
      {
        chipId: selectedChip,
        qid: deleteTarget.qid,
        parameterName: deleteTarget.parameterName,
      },
      {
        onSuccess: async () => {
          setDeleteTarget(null);
          setEditingCell(null);
          await Promise.all([refetch(), refetchQubits()]);
        },
      },
    );
  }, [deleteMutation, deleteTarget, refetch, refetchQubits, selectedChip]);

  const viewParameterCount =
    viewMode === "import"
      ? Object.keys(importParameters).length
      : Object.keys(data?.parameters ?? {}).length;
  const viewIsLoading = isLoadingQubits || (viewMode === "import" && isLoading);
  const viewIsError = isQubitListError || (viewMode === "import" && isError);
  const viewIsRefreshing = isRefetchingQubits || (viewMode === "import" && isRefetching);

  return {
    selectedChip,
    viewMode,
    searchQuery,
    setSearchQuery,
    statusFilter,
    setStatusFilter,
    expandedParams,
    selectedQubits,
    editedValues,
    editingCell,
    setEditingCell,
    editingDraft,
    setEditingDraft,
    deleteTarget,
    setDeleteTarget,
    confirmDialog,
    data,
    importMutation,
    deleteMutation,
    counts,
    toggleParam,
    toggleQubit,
    setEditedValue,
    resetEditedValue,
    selectAllInParam,
    clearParamSelection,
    selectedCount,
    editedCount,
    visibleParameters,
    handleChipSelect,
    handleViewChange,
    handleRefresh,
    collectImportEntries,
    requestImport,
    handleConfirmImport,
    handleCancelImport,
    handleConfirmDelete,
    viewParameterCount,
    viewIsLoading,
    viewIsError,
    viewIsRefreshing,
  };
}

export type SeedParametersState = ReturnType<typeof useSeedParameters>;
