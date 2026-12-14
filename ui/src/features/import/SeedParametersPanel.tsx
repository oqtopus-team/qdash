import {
  Database,
  Check,
  AlertCircle,
  Loader2,
  ChevronDown,
  RefreshCw,
  Search,
  Pencil,
  FileInput,
  LockKeyhole,
} from "lucide-react";

import { ChipSelector } from "@/components/selectors/ChipSelector";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";

import { SeedImportConfirmDialog } from "./SeedImportConfirmDialog";
import { SeedParameterCard } from "./SeedParameterCard";
import { formatValue, type SeedStatusFilter } from "./seedParameters";
import { useSeedParameters } from "./useSeedParameters";

export function SeedParametersPanel() {
  const state = useSeedParameters();
  const {
    selectedChip,
    viewMode,
    searchQuery,
    setSearchQuery,
    statusFilter,
    setStatusFilter,
    deleteTarget,
    setDeleteTarget,
    confirmDialog,
    data,
    importMutation,
    deleteMutation,
    counts,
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
  } = state;

  return (
    <div className="card card-border bg-base-100 shadow-sm">
      <div className="card-body gap-5 p-4 sm:p-6">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-3">
            <div className="rounded-box bg-primary/10 p-2 text-primary">
              <Database className="h-5 w-5" aria-hidden="true" />
            </div>
            <div>
              <h3 className="card-title">Calibration data</h3>
              <p className="text-xs text-base-content/60">
                Inspect current values or review operational settings from YAML.
              </p>
            </div>
          </div>
          {selectedChip && (
            <button
              type="button"
              className="btn btn-sm btn-ghost self-start sm:self-auto"
              onClick={() => void handleRefresh()}
              disabled={viewIsRefreshing}
            >
              <RefreshCw
                data-icon="inline-start"
                className={viewIsRefreshing ? "animate-spin" : undefined}
              />
              Refresh
            </button>
          )}
        </div>

        <div
          role="tablist"
          aria-label="Calibration data view"
          className="tabs tabs-border w-full sm:w-fit"
        >
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === "database"}
            className={`tab gap-2 ${viewMode === "database" ? "tab-active" : ""}`}
            onClick={() => handleViewChange("database")}
          >
            <Database className="h-4 w-4" aria-hidden="true" />
            Calibration database
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === "import"}
            className={`tab gap-2 ${viewMode === "import" ? "tab-active" : ""}`}
            onClick={() => handleViewChange("import")}
          >
            <Pencil className="h-4 w-4" aria-hidden="true" />
            Modify parameters
          </button>
        </div>

        <div className="rounded-box border border-base-300 bg-base-200/50 p-4">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
            <div className="max-w-2xl">
              <p className="text-sm font-medium">
                {viewMode === "database" ? "Latest database values" : "Modify current parameters"}
              </p>
              <p className="mt-1 text-xs leading-relaxed text-base-content/60">
                {viewMode === "database"
                  ? "Read-only view of the latest calibration values stored in QDash."
                  : "Compare YAML candidates with QDash, edit proposed values, delete invalid current values, and review updates before applying them."}
              </p>
            </div>
            <div className="form-control w-full lg:max-w-sm">
              <label className="label pt-0">
                <span className="label-text text-xs font-medium">Target chip</span>
              </label>
              <ChipSelector selectedChip={selectedChip} onChipSelect={handleChipSelect} />
            </div>
          </div>
        </div>

        {viewMode === "import" && (
          <div className="alert alert-info alert-soft" role="note">
            <LockKeyhole className="h-5 w-5" aria-hidden="true" />
            <div>
              <p className="text-sm font-medium">Measured frequencies are protected</p>
              <p className="text-xs">
                qubit_frequency and resonator_frequency are updated by calibration experiments, not
                by YAML import.
              </p>
            </div>
          </div>
        )}

        {/* Loading State */}
        {viewIsLoading && selectedChip && (
          <div className="flex justify-center py-8">
            <span className="loading loading-spinner loading-md"></span>
          </div>
        )}

        {viewIsError && selectedChip && (
          <div className="alert alert-error alert-soft mb-4" role="alert">
            <AlertCircle className="h-5 w-5" />
            <span className="flex-1">Failed to load calibration values for {selectedChip}.</span>
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => void handleRefresh()}
            >
              Retry
            </button>
          </div>
        )}

        {/* Summary Stats */}
        {viewMode === "import" && data && counts.total > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <div className="badge badge-success gap-1">
              <span className="font-medium">{counts.new}</span> New
            </div>
            <div className="badge badge-warning gap-1">
              <span className="font-medium">{counts.different}</span> Different
            </div>
            <div className="badge badge-ghost gap-1">
              <span className="font-medium">{counts.same}</span> Same
            </div>
            {editedCount > 0 && (
              <div className="badge badge-info gap-1">
                <Pencil className="h-3 w-3" />
                <span className="font-medium">{editedCount}</span> Edited
              </div>
            )}
          </div>
        )}

        {/* Import Success */}
        {viewMode === "import" && importMutation.isSuccess && (
          <div className="alert alert-success mb-4">
            <Check className="h-5 w-5" />
            <span>
              Applied {importMutation.data?.data?.imported_count} calibration values successfully
            </span>
          </div>
        )}

        {/* Import Error */}
        {viewMode === "import" && importMutation.isError && (
          <div className="alert alert-error mb-4">
            <AlertCircle className="h-5 w-5" />
            <span>Update failed: {String(importMutation.error)}</span>
          </div>
        )}

        {viewMode === "import" && deleteMutation.isSuccess && (
          <div className="alert alert-success mb-4" role="status">
            <Check className="h-5 w-5" />
            <span>Calibration value deleted.</span>
          </div>
        )}

        {viewMode === "import" && deleteMutation.isError && (
          <div className="alert alert-error mb-4" role="alert">
            <AlertCircle className="h-5 w-5" />
            <span>Delete failed: {String(deleteMutation.error)}</span>
          </div>
        )}

        {data && viewParameterCount > 0 && (
          <div className="flex flex-col gap-3 rounded-box border border-base-300 bg-base-100 p-3 sm:flex-row sm:items-center sm:justify-between">
            <label className="input input-sm input-bordered flex w-full items-center gap-2 sm:max-w-xs">
              <Search className="h-4 w-4 text-base-content/40" aria-hidden="true" />
              <input
                type="search"
                className="grow"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder="Find a parameter"
                aria-label="Find a parameter"
              />
            </label>
            {viewMode === "import" && (
              <div className="flex items-center gap-2">
                <label htmlFor="seed-status-filter" className="text-xs text-base-content/60">
                  Show
                </label>
                <select
                  id="seed-status-filter"
                  className="select select-sm select-bordered"
                  value={statusFilter}
                  onChange={(event) => setStatusFilter(event.target.value as SeedStatusFilter)}
                >
                  <option value="changes">Changes only</option>
                  <option value="new">New only</option>
                  <option value="different">Different only</option>
                  <option value="same">Same only</option>
                  <option value="all">All values</option>
                </select>
              </div>
            )}
          </div>
        )}

        {viewMode === "import" &&
          data &&
          (counts.new > 0 || counts.different > 0 || editedCount > 0) && (
            <div className="sticky top-16 z-20 flex flex-col gap-3 rounded-box border border-base-300 bg-base-100/95 p-3 shadow-sm backdrop-blur sm:flex-row sm:items-center sm:justify-between">
              <div className="text-xs text-base-content/60">
                <span className="font-medium text-base-content">
                  {visibleParameters.length} parameters shown
                </span>
                {selectedCount > 0 && <span> · {selectedCount} values selected</span>}
                {editedCount > 0 && <span> · {editedCount} manually edited</span>}
              </div>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button type="button" className="btn btn-primary btn-sm gap-2">
                    {importMutation.isPending ? (
                      <>
                        <Loader2 data-icon="inline-start" className="animate-spin" />
                        Importing...
                      </>
                    ) : (
                      <>
                        <Database data-icon="inline-start" />
                        Import from YAML
                        <ChevronDown data-icon="inline-end" />
                      </>
                    )}
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-64">
                  <DropdownMenuItem
                    onSelect={() => requestImport("all")}
                    disabled={importMutation.isPending}
                  >
                    Review all YAML changes ({collectImportEntries("all").length})
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onSelect={() => requestImport("selected")}
                    disabled={importMutation.isPending || selectedCount === 0}
                  >
                    Review selected changes ({selectedCount})
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}

        {/* Parameters List */}
        {data && viewParameterCount > 0 && visibleParameters.length > 0 && (
          <div className="space-y-2">
            {visibleParameters.map(([paramName, paramData]) => (
              <SeedParameterCard
                key={paramName}
                paramName={paramName}
                paramData={paramData}
                state={state}
              />
            ))}
          </div>
        )}

        {data && viewParameterCount > 0 && visibleParameters.length === 0 && (
          <div className="rounded-[var(--radius-box)] border border-dashed border-base-300 py-10 text-center">
            <Search className="mx-auto mb-2 h-8 w-8 text-base-content/25" aria-hidden="true" />
            <p className="text-sm font-medium">No parameters match this view</p>
            <p className="mt-1 text-xs text-base-content/60">
              Try another search or status filter.
            </p>
          </div>
        )}

        {/* Empty State */}
        {data && viewParameterCount === 0 && (
          <div className="text-center py-8 text-base-content/60">
            {viewMode === "database" ? (
              <Database className="h-12 w-12 mx-auto mb-2 opacity-30" />
            ) : (
              <FileInput className="h-12 w-12 mx-auto mb-2 opacity-30" />
            )}
            <p>
              {viewMode === "database"
                ? "No calibration parameters found for this chip."
                : "No permitted YAML parameter files were found for this chip."}
            </p>
          </div>
        )}

        {/* No Chip Selected */}
        {!selectedChip && (
          <div className="text-center py-8 text-base-content/60">
            <p>Select a chip to view its latest calibration values.</p>
          </div>
        )}

        <ConfirmDialog
          open={deleteTarget !== null}
          title="Delete calibration value?"
          description={
            deleteTarget ? (
              <>
                Delete <strong>{deleteTarget.parameterName}</strong> for qubit {deleteTarget.qid} (
                {[formatValue(deleteTarget.value), deleteTarget.unit].filter(Boolean).join(" ")})
                from the current calibration database. Historical results are retained, but tasks
                requiring this value may fail until it is calibrated or imported again.
              </>
            ) : null
          }
          confirmLabel="Delete value"
          destructive
          pending={deleteMutation.isPending}
          onConfirm={handleConfirmDelete}
          onOpenChange={(open) => !open && setDeleteTarget(null)}
        />

        {/* Overwrite Confirmation Dialog */}
        {confirmDialog.open && (
          <SeedImportConfirmDialog
            selectedChip={selectedChip}
            entries={confirmDialog.entries}
            isPending={importMutation.isPending}
            onConfirm={handleConfirmImport}
            onCancel={handleCancelImport}
          />
        )}
      </div>
    </div>
  );
}
