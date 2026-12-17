import type { ReactNode } from "react";

import type { LucideIcon } from "lucide-react";
import { X } from "lucide-react";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import {
  Command,
  CommandDialog,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/Command";
import { FlowBackendSelect } from "@/features/workflow/editor/FlowBackendSelect";
import { FlowSchedulePanel } from "@/features/workflow/FlowSchedulePanel";
import type { FlowDocument } from "@/features/workflow/useFlowDocument";

/** The properties modal: every property of the active pane's workflow, and its schedules. */
export function WorkflowPropertiesDialog({
  doc,
  onClose,
}: {
  doc: FlowDocument;
  onClose: () => void;
}) {
  const name = doc.name ?? "";
  const { propertyErrors } = doc;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md max-h-[calc(100vh-8rem)]">
        <div className="flex justify-between items-center mb-4">
          <DialogTitle>Properties</DialogTitle>
          <button
            type="button"
            onClick={onClose}
            className="btn btn-ghost btn-sm btn-square"
            aria-label="Close properties"
          >
            <X size={16} />
          </button>
        </div>
        <DialogDescription className="sr-only">
          View and edit workflow metadata and schedules.
        </DialogDescription>

        <div className="space-y-4">
          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-name" className="label">
              <span className="label-text text-xs">Flow Name</span>
            </label>
            <input
              id="flow-name"
              type="text"
              className="input input-bordered input-sm"
              value={name}
              disabled
            />
            <label className="label">
              <span className="label-text-alt text-xs">Cannot be changed</span>
            </label>
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-description" className="label">
              <span className="label-text text-xs">Description</span>
            </label>
            <textarea
              id="flow-description"
              className="textarea textarea-bordered textarea-sm"
              placeholder="Describe your flow..."
              value={doc.description}
              onChange={(e) => doc.setDescription(e.target.value)}
              rows={3}
            />
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-entrypoint" className="label">
              <span className="label-text text-xs">Entrypoint Function</span>
            </label>
            <input
              id="flow-entrypoint"
              type="text"
              placeholder="simple_flow"
              className="input input-bordered input-sm"
              value={doc.flowFunctionName}
              onChange={(e) => doc.setFlowFunctionName(e.target.value)}
            />
            <label className="label">
              <span className="label-text-alt text-xs">
                The @flow decorated function name in your code
              </span>
            </label>
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-username" className="label">
              <span className="label-text text-xs">Username *</span>
            </label>
            <input
              id="flow-username"
              type="text"
              placeholder="your_username"
              className={`input input-bordered input-sm ${propertyErrors.username ? "input-error" : ""}`}
              aria-invalid={Boolean(propertyErrors.username)}
              aria-describedby={propertyErrors.username ? "flow-username-error" : undefined}
              value={doc.username}
              onChange={(e) => doc.setUsername(e.target.value)}
            />
            {propertyErrors.username && (
              <p id="flow-username-error" className="mt-1 text-xs text-error">
                {propertyErrors.username.message}
              </p>
            )}
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-chip-id" className="label">
              <span className="label-text text-xs">Chip ID *</span>
            </label>
            <input
              id="flow-chip-id"
              type="text"
              placeholder="64Qv3"
              className="input input-bordered input-sm"
              value={doc.chipId}
              onChange={(e) => doc.setChipId(e.target.value)}
            />
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-backend" className="label">
              <span className="label-text text-xs">Backend</span>
            </label>
            <FlowBackendSelect
              id="flow-backend"
              value={doc.backend}
              onChange={doc.setBackend}
              describedBy="flow-backend-help"
            />
            <p id="flow-backend-help" className="label text-xs">
              Its work pool runs the flow; the default backend when none is chosen
            </p>
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-tags" className="label">
              <span className="label-text text-xs">Tags</span>
            </label>
            <input
              id="flow-tags"
              type="text"
              placeholder="tag1, tag2, tag3"
              className="input input-bordered input-sm"
              value={doc.tags}
              onChange={(e) => doc.setTags(e.target.value)}
            />
            <label className="label">
              <span className="label-text-alt text-xs">Comma-separated</span>
            </label>
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-folder" className="label">
              <span className="label-text text-xs">Folder</span>
            </label>
            <input
              id="flow-folder"
              type="text"
              placeholder="daily/t1"
              className="input input-bordered input-sm"
              value={doc.folder}
              onChange={(e) => doc.setFolder(e.target.value)}
            />
            <label className="label">
              <span className="label-text-alt text-xs">
                Where it sits in your space on the Workflow page; "/" nests
              </span>
            </label>
          </div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-interval" className="label">
              <span className="label-text text-xs">Default Interval (ns)</span>
            </label>
            <input
              id="flow-interval"
              type="text"
              placeholder="150 * 1024"
              className="input input-bordered input-sm"
              value={doc.defaultInterval}
              onChange={(e) => doc.setDefaultInterval(e.target.value)}
            />
            <label className="label">
              <span className="label-text-alt text-xs">
                Default: 150 * 1024 (153600 ns). Expression format supported.
              </span>
            </label>
          </div>

          <div className="divider my-2"></div>

          <div className="form-control flex flex-col gap-1">
            <label htmlFor="flow-file-path" className="label">
              <span className="label-text text-xs">File Path</span>
            </label>
            <input
              id="flow-file-path"
              type="text"
              className="input input-bordered input-sm text-xs"
              value={doc.flow?.file_path || ""}
              disabled
            />
          </div>

          {/* Flow Schedules Section */}
          <div className="divider my-2"></div>
          <FlowSchedulePanel flowName={name} archived={doc.flow?.is_archived === true} />
        </div>

        <div className="modal-action">
          <button type="button" onClick={onClose} className="btn">
            Close
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** Confirms deleting a workflow; it cannot be dismissed while the deletion is in flight. */
export function DeleteFlowDialog({
  isPending,
  onCancel,
  onConfirm,
  children,
}: {
  isPending: boolean;
  onCancel: () => void;
  onConfirm: () => void;
  /** What is deleted, shown as the dialog's description. */
  children: ReactNode;
}) {
  return (
    <ConfirmDialog
      open
      title="Delete Flow"
      description={children}
      confirmLabel="Delete"
      onConfirm={onConfirm}
      onOpenChange={(open) => !open && onCancel()}
      pending={isPending}
      destructive
    />
  );
}

/** A command palette entry; a disabled one is listed but cannot be run. */
export interface EditorCommand {
  id: string;
  label: string;
  shortcut: string;
  icon: LucideIcon;
  action: () => void;
  enabled: boolean;
}

/** The command palette: runs the selected command and closes. */
export function WorkflowCommandPalette({
  open,
  onOpenChange,
  commands,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  commands: EditorCommand[];
}) {
  const executeCommand = (cmd: EditorCommand) => {
    if (!cmd.enabled) return;
    onOpenChange(false);
    cmd.action();
  };

  return (
    <CommandDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Command Palette"
      description="Search for an editor command, then press Enter to run it."
    >
      <Command loop label="Workflow commands">
        <CommandInput
          id="workflow-command-palette-search"
          name="workflowCommandPaletteSearch"
          placeholder="Type a command..."
        />
        <CommandList>
          <CommandEmpty>No matching commands</CommandEmpty>
          {commands.map((cmd) => (
            <CommandItem
              key={cmd.id}
              value={cmd.label}
              keywords={[cmd.id]}
              disabled={!cmd.enabled}
              onSelect={() => executeCommand(cmd)}
            >
              <cmd.icon size={14} className="shrink-0 opacity-60" aria-hidden="true" />
              <span className="flex-1">{cmd.label}</span>
              {cmd.shortcut && (
                <kbd className="rounded bg-base-300 px-1.5 py-0.5 text-xs text-base-content/40">
                  {cmd.shortcut}
                </kbd>
              )}
            </CommandItem>
          ))}
        </CommandList>
      </Command>
    </CommandDialog>
  );
}
