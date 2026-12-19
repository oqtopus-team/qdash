import { Link as LinkIcon } from "lucide-react";

import { CopyFeedbackIcon } from "@/components/ui/CopyFeedbackIcon";
import { useToast } from "@/components/ui/Toast";
import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";
import { copyText } from "@/lib/utils/clipboard";

/** Copies a link to the clipboard, confirms it in place for two seconds, and in a toast. */
export function CopyLinkButton({
  url,
  label = "Copy link",
  className = "btn btn-ghost btn-sm",
  disabled = false,
}: {
  /** The link to copy; the current page when omitted. */
  url?: string;
  label?: string;
  className?: string;
  disabled?: boolean;
}) {
  const toast = useToast();
  const { copied, markCopied, resetCopied } = useCopiedFeedback();
  const handleCopy = async () => {
    try {
      await copyText(url ?? window.location.href);
      markCopied();
      toast.success("Link copied");
    } catch {
      resetCopied();
      toast.error("Failed to copy the link");
    }
  };
  return (
    <button type="button" className={className} onClick={handleCopy} disabled={disabled}>
      <CopyFeedbackIcon copied={copied} icon={LinkIcon} data-icon="inline-start" />
      {/* Both texts share one grid cell so the button keeps the wider width; the toast
          announces the copy, so the inline text is not a live region. */}
      <span className="inline-grid">
        <span className={`[grid-area:1/1] ${copied ? "invisible" : ""}`} aria-hidden={copied}>
          {label}
        </span>
        <span className={`[grid-area:1/1] ${copied ? "" : "invisible"}`} aria-hidden={!copied}>
          Copied
        </span>
      </span>
    </button>
  );
}
