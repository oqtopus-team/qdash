import type { Control } from "react-hook-form";
import { useController } from "react-hook-form";

import { formatByteSize } from "@/lib/utils/executionFiles";

import { FieldError } from "./FieldError";
import type { ProjectImportFormValues } from "./projectImportForm";

interface ProjectImportArchiveFieldProps {
  control: Control<ProjectImportFormValues>;
  onSelect: (file: File | null) => void;
  disabled: boolean;
}

/** The exported ZIP file to upload, for an import from another deployment. */
export function ProjectImportArchiveField({
  control,
  onSelect,
  disabled,
}: ProjectImportArchiveFieldProps) {
  const { field, fieldState } = useController({ control, name: "archiveFile" });
  const file = field.value;
  const error = fieldState.error?.message;
  const describedBy = [
    error && "project-import-archive-error",
    file && "project-import-archive-selected",
    "project-import-archive-help",
  ];

  return (
    <div className="min-w-0">
      <label className="label text-sm font-medium" htmlFor="project-import-archive">
        Calibration ZIP file
      </label>
      <input
        ref={field.ref}
        id="project-import-archive"
        name={field.name}
        type="file"
        accept=".zip,application/zip"
        className={`file-input file-input-bordered w-full ${error ? "file-input-error" : ""}`}
        aria-invalid={Boolean(error)}
        aria-describedby={describedBy.filter(Boolean).join(" ")}
        disabled={disabled}
        onBlur={field.onBlur}
        onChange={(event) => onSelect(event.target.files?.[0] ?? null)}
      />
      <FieldError id="project-import-archive-error" message={error} />
      {file && (
        <p id="project-import-archive-selected" className="mt-1 text-sm wrap-anywhere">
          Selected: <span className="font-mono">{file.name}</span> ({formatByteSize(file.size)})
        </p>
      )}
      <p id="project-import-archive-help" className="mt-1 text-xs text-base-content/60">
        Choose a .qdash.zip calibration snapshot exported from QDash, up to 20 MB
      </p>
    </div>
  );
}
