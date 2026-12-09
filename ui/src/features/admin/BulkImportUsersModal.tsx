"use client";

import { useState } from "react";

import type { BulkUserImportResponse } from "@/schemas";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { formatDate } from "@/lib/utils/datetime";
import { saveBlob } from "@/lib/utils/download";

function csvEscape(value: unknown): string {
  const text = value == null ? "" : String(value);
  if (/[",\n\r]/.test(text)) {
    return `"${text.split('"').join('""')}"`;
  }
  return text;
}

function buildBulkImportResultCsv(result: BulkUserImportResponse): string {
  const headers = [
    "row_number",
    "username",
    "display_name",
    "organization",
    "system_role",
    "initial_password",
    "status",
    "message",
  ];
  const rows = result.results.map((row) =>
    [
      row.row_number,
      row.username,
      row.display_name,
      row.organization,
      row.system_role,
      row.initial_password,
      row.status,
      row.message,
    ]
      .map(csvEscape)
      .join(","),
  );
  return [headers.join(","), ...rows].join("\n");
}

function downloadBulkImportResult(result: BulkUserImportResponse) {
  const csv = buildBulkImportResultCsv(result);
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  saveBlob(blob, `qdash-user-import-${formatDate(new Date().toISOString())}.csv`);
}

/** Dialog that imports users from a CSV file and offers the per-row result as a CSV. */
export function BulkImportUsersModal({
  onClose,
  onImport,
  isLoading,
  error,
}: {
  onClose: () => void;
  onImport: (file: File) => Promise<BulkUserImportResponse>;
  isLoading: boolean;
  error: Error | unknown | null;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<BulkUserImportResponse | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);

  const handleImport = async () => {
    setLocalError(null);
    if (!file) {
      setLocalError("CSV file is required");
      return;
    }

    try {
      const importResult = await onImport(file);
      setResult(importResult);
    } catch {
      // Error is shown from mutation state.
    }
  };

  const displayError = localError || (error ? "Failed to import users from CSV." : null);

  return (
    <Dialog open onOpenChange={(open) => !open && !isLoading && onClose()}>
      <DialogContent className="max-w-4xl">
        <DialogTitle className="mb-4">Bulk Import Users</DialogTitle>
        <DialogDescription className="sr-only">
          Import user accounts from a CSV file and download the result.
        </DialogDescription>

        {displayError && (
          <div className="alert alert-error mb-4">
            <span>{displayError}</span>
          </div>
        )}

        {result ? (
          <div className="space-y-4">
            <div className="stats stats-vertical sm:stats-horizontal w-full bg-base-200">
              <div className="stat">
                <div className="stat-title">Created</div>
                <div className="stat-value text-success">{result.created}</div>
              </div>
              <div className="stat">
                <div className="stat-title">Skipped</div>
                <div className="stat-value">{result.skipped}</div>
              </div>
              <div className="stat">
                <div className="stat-title">Failed</div>
                <div className="stat-value text-error">{result.failed}</div>
              </div>
            </div>

            <div className="overflow-x-auto rounded-lg border border-base-300">
              <table className="table table-sm">
                <thead>
                  <tr>
                    <th>Row</th>
                    <th>Username</th>
                    <th>Organization</th>
                    <th>Role</th>
                    <th>Status</th>
                    <th>Message</th>
                  </tr>
                </thead>
                <tbody>
                  {result.results.map((row) => (
                    <tr key={`${row.row_number}-${row.username}`}>
                      <td>{row.row_number}</td>
                      <td className="font-mono">{row.username || "-"}</td>
                      <td>{row.organization || "-"}</td>
                      <td>{row.system_role || "-"}</td>
                      <td>
                        <span
                          className={`badge badge-sm ${
                            row.status === "created"
                              ? "badge-success"
                              : row.status === "failed"
                                ? "badge-error"
                                : "badge-ghost"
                          }`}
                        >
                          {row.status}
                        </span>
                      </td>
                      <td className="max-w-xs truncate">{row.message || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="alert alert-info">
              <span>
                Download the result CSV now. Generated passwords are not stored in plain text and
                cannot be shown again later.
              </span>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="form-control">
              <label className="label">
                <span className="label-text font-medium">CSV File</span>
              </label>
              <input
                type="file"
                accept=".csv,text/csv"
                className="file-input file-input-bordered w-full"
                onChange={(event) => setFile(event.target.files?.[0] ?? null)}
              />
            </div>

            <div className="rounded-lg border border-base-300 bg-base-100 p-3">
              <div className="text-sm font-medium">Expected columns</div>
              <pre className="mt-2 overflow-x-auto rounded bg-base-200 p-3 text-xs">
                username,display_name,organization,system_role
                {"\n"}
                alice,Alice Sato,Example Lab,user
                {"\n"}
                bob,Bob Tanaka,Operations,admin
              </pre>
              <p className="mt-2 text-xs text-base-content/60">
                Add users to projects from the Projects tab after importing accounts.
              </p>
            </div>
          </div>
        )}

        <div className="modal-action">
          <button type="button" className="btn" onClick={onClose} disabled={isLoading}>
            {result ? "Close" : "Cancel"}
          </button>
          {result ? (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => downloadBulkImportResult(result)}
            >
              Download CSV
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-primary"
              onClick={handleImport}
              disabled={isLoading || !file}
            >
              {isLoading ? (
                <span className="loading loading-spinner loading-sm"></span>
              ) : (
                "Import Users"
              )}
            </button>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
