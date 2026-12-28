import { Download } from "lucide-react";
import { useState } from "react";

import { downloadZipFile } from "@/client/file/file";
import { getApiErrorMessage, parseBlobErrorBody } from "@/lib/utils/apiError";
import { downloadFilename, saveBlob } from "@/lib/utils/download";

interface FilesBulkDownloadButtonProps {
  disabled?: boolean;
  onError: (message: string) => void;
}

/** Downloads the entire config file tree as a single ZIP archive. */
export function useConfigZipDownload(onError: (message: string) => void) {
  const [isDownloading, setIsDownloading] = useState(false);

  /** Fetches the config tree as a ZIP blob and saves it via a temporary link. */
  const download = async () => {
    if (isDownloading) return;

    setIsDownloading(true);
    try {
      const response = await downloadZipFile({ path: "." }, { responseType: "blob" });
      // The OpenAPI document declares no 200 body for this route, so the generated client
      // types `data` as `void`; with `responseType: "blob"` Axios delivers a Blob.
      const archive: unknown = response.data;
      if (!(archive instanceof Blob)) {
        throw new Error("The server did not return a ZIP archive");
      }
      const blob = new Blob([archive], { type: "application/zip" });
      saveBlob(blob, downloadFilename(response.headers["content-disposition"], "config-files.zip"));
    } catch (error) {
      onError(
        getApiErrorMessage(await parseBlobErrorBody(error), "Failed to download config files"),
      );
    } finally {
      setIsDownloading(false);
    }
  };

  return { download, isDownloading };
}

/**
 * Button that downloads the entire config file tree as a single ZIP archive.
 */
export function FilesBulkDownloadButton({
  disabled = false,
  onError,
}: FilesBulkDownloadButtonProps) {
  const { download: handleDownload, isDownloading } = useConfigZipDownload(onError);

  return (
    <button
      type="button"
      className="btn btn-sm btn-outline"
      onClick={handleDownload}
      disabled={disabled || isDownloading}
      title="Download all config files as a ZIP archive"
    >
      {isDownloading ? (
        <span
          data-icon="inline-start"
          className="loading loading-spinner loading-xs"
          aria-hidden="true"
        />
      ) : (
        <Download data-icon="inline-start" aria-hidden="true" />
      )}
      <span className="hidden sm:inline">{isDownloading ? "Downloading..." : "Download"}</span>
    </button>
  );
}
