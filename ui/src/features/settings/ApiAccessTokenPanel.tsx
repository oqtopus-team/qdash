import { useEffect, useState } from "react";
import { Info, Loader2, Play } from "lucide-react";

import { CopyFeedbackIcon } from "@/components/ui/CopyFeedbackIcon";
import { PasswordField } from "@/components/ui/PasswordField";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";
import { API_BASE_URL } from "@/lib/api/baseUrl";
import { copyText } from "@/lib/utils/clipboard";

type CurlMode = "standard" | "cloudflare";

type TestResult = {
  status: "success" | "error";
  message: string;
  responseBody: string;
};

const TEST_PATH = "/auth/me";

function resolveApiUrl() {
  const normalizedApiUrl = API_BASE_URL.replace(/\/$/, "");

  if (/^https?:\/\//.test(normalizedApiUrl)) {
    return normalizedApiUrl;
  }

  if (typeof window !== "undefined") {
    return `${window.location.origin}${normalizedApiUrl.startsWith("/") ? "" : "/"}${normalizedApiUrl}`;
  }

  return normalizedApiUrl || "http://127.0.0.1:5715";
}

function maskSecret(value: string) {
  if (!value) return "<cloudflare-client-secret>";
  if (value.length <= 8) return "********";
  return `${value.slice(0, 4)}...${value.slice(-4)}`;
}

function formatResponseBody(responseText: string, contentType: string) {
  if (!responseText) {
    return { parsedBody: null, responseBody: "<empty response>" };
  }

  if (!contentType.includes("application/json")) {
    return { parsedBody: null, responseBody: responseText };
  }

  try {
    const parsedBody = JSON.parse(responseText);
    return { parsedBody, responseBody: JSON.stringify(parsedBody, null, 2) };
  } catch {
    return { parsedBody: null, responseBody: responseText };
  }
}

/** API token panel that shows the access token, a curl example and a request test. */
export function ApiAccessTokenPanel() {
  const { accessToken } = useAuth();
  const { projectId } = useProject();
  const toast = useToast();
  const { copied, markCopied, resetCopied } = useCopiedFeedback();
  const {
    copied: copiedCurl,
    markCopied: markCurlCopied,
    resetCopied: resetCurlCopied,
  } = useCopiedFeedback();
  const {
    copied: copiedResponse,
    markCopied: markResponseCopied,
    resetCopied: resetResponseCopied,
  } = useCopiedFeedback();
  const [curlMode, setCurlMode] = useState<CurlMode>("standard");
  const [showToken, setShowToken] = useState(false);
  const [showCfSecret, setShowCfSecret] = useState(false);
  const [apiUrl, setApiUrl] = useState(() => API_BASE_URL.replace(/\/$/, ""));
  const [cfAccessClientId, setCfAccessClientId] = useState("");
  const [cfAccessClientSecret, setCfAccessClientSecret] = useState("");
  const [requestProjectId, setRequestProjectId] = useState("");
  const [isTestingCurl, setIsTestingCurl] = useState(false);
  const [testResult, setTestResult] = useState<TestResult | null>(null);

  useEffect(() => {
    setApiUrl(resolveApiUrl());
  }, []);

  useEffect(() => {
    setRequestProjectId((currentProjectId) => currentProjectId || projectId || "");
  }, [projectId]);

  const tokenForDisplay = showToken && accessToken ? accessToken : "<your-token>";
  const tokenForCopy = accessToken || "<your-token>";
  const projectIdForCopy = requestProjectId || "<project-id>";
  const cfClientIdForCopy = cfAccessClientId || "<cloudflare-client-id>";
  const cfClientSecretForCopy = cfAccessClientSecret || "<cloudflare-client-secret>";
  const cfClientIdForDisplay = cfAccessClientId || "<cloudflare-client-id>";
  const cfClientSecretForDisplay = showCfSecret
    ? cfClientSecretForCopy
    : maskSecret(cfAccessClientSecret);
  const curlHeaders =
    curlMode === "cloudflare"
      ? [
          `-H "CF-Access-Client-Id: ${cfClientIdForCopy}"`,
          `-H "CF-Access-Client-Secret: ${cfClientSecretForCopy}"`,
          `-H "Authorization: Bearer ${tokenForCopy}"`,
          `-H "X-Project-Id: ${projectIdForCopy}"`,
        ]
      : [`-H "Authorization: Bearer ${tokenForCopy}"`, `-H "X-Project-Id: ${projectIdForCopy}"`];
  const curlDisplayHeaders =
    curlMode === "cloudflare"
      ? [
          `-H "CF-Access-Client-Id: ${cfClientIdForDisplay}"`,
          `-H "CF-Access-Client-Secret: ${cfClientSecretForDisplay}"`,
          `-H "Authorization: Bearer ${tokenForDisplay}"`,
          `-H "X-Project-Id: ${projectIdForCopy}"`,
        ]
      : [`-H "Authorization: Bearer ${tokenForDisplay}"`, `-H "X-Project-Id: ${projectIdForCopy}"`];
  const curlLineBreak = " \\" + "\n  ";
  const curlCommand = ["curl", ...curlHeaders, `${apiUrl}${TEST_PATH}`].join(curlLineBreak);

  const handleCopyToken = async () => {
    if (!accessToken) return;
    try {
      await copyText(accessToken);
    } catch {
      resetCopied();
      toast.error("Failed to copy token");
      return;
    }
    markCopied();
  };

  const handleCopyCurl = async () => {
    try {
      await copyText(curlCommand);
    } catch {
      resetCurlCopied();
      toast.error("Failed to copy curl command");
      return;
    }
    markCurlCopied();
  };

  const handleCopyResponse = async () => {
    if (!testResult) return;
    try {
      await copyText(testResult.responseBody);
    } catch {
      resetResponseCopied();
      toast.error("Failed to copy response");
      return;
    }
    markResponseCopied();
  };

  const handleRunCurl = async () => {
    setIsTestingCurl(true);
    resetResponseCopied();
    setTestResult(null);

    try {
      const headers = new Headers();
      headers.set("Authorization", `Bearer ${tokenForCopy}`);
      headers.set("X-Project-Id", projectIdForCopy);

      if (curlMode === "cloudflare") {
        headers.set("CF-Access-Client-Id", cfClientIdForCopy);
        headers.set("CF-Access-Client-Secret", cfClientSecretForCopy);
      }

      const response = await fetch(`${apiUrl}${TEST_PATH}`, { headers });
      const contentType = response.headers.get("content-type") || "";
      const responseText = await response.text();
      const { parsedBody, responseBody } = formatResponseBody(responseText, contentType);
      const username = typeof parsedBody?.username === "string" ? ` (${parsedBody.username})` : "";

      setTestResult({
        status: response.ok ? "success" : "error",
        message: `${response.status} ${response.statusText || "Response"}${username}`,
        responseBody: responseBody || "<empty response>",
      });
    } catch (error) {
      setTestResult({
        status: "error",
        message: error instanceof Error ? error.message : "Request failed",
        responseBody: error instanceof Error ? error.stack || error.message : "Request failed",
      });
    } finally {
      setIsTestingCurl(false);
    }
  };

  return (
    <div className="card bg-base-200 shadow-sm" key="api">
      <div className="card-body">
        <h2 className="card-title mb-4">API Access Token</h2>
        <div className="flex flex-col gap-6">
          <div className="flex flex-col gap-3">
            <p className="text-sm text-base-content/70">
              Use this token to authenticate API requests. Include it in the Authorization header:
            </p>
            <code className="rounded-lg bg-base-300 p-3 text-sm">
              Authorization: Bearer {"<your-token>"}
            </code>
          </div>

          <div className="flex flex-col gap-3">
            <label htmlFor="api-access-token" className="text-sm font-medium">
              Your Access Token
            </label>
            <div className="flex gap-2">
              <PasswordField
                id="api-access-token"
                value={accessToken || ""}
                readOnly
                autoComplete="off"
                visible={showToken}
                onVisibleChange={setShowToken}
                toggleLabel="Show access token"
                className="min-w-0 flex-1"
                inputClassName="font-mono text-sm"
              />
              <button
                className={`btn ${copied ? "btn-success" : "btn-primary"}`}
                onClick={handleCopyToken}
                type="button"
              >
                <CopyFeedbackIcon copied={copied} tone="current" data-icon="inline-start" />
                {copied ? "Copied!" : "Copy"}
              </button>
            </div>
          </div>

          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              <label className="text-sm font-medium">Example Usage (curl)</label>
              <div className="tabs tabs-box tabs-sm w-fit">
                <button
                  className={`tab ${curlMode === "standard" ? "tab-active" : ""}`}
                  onClick={() => setCurlMode("standard")}
                  type="button"
                >
                  Standard
                </button>
                <button
                  className={`tab ${curlMode === "cloudflare" ? "tab-active" : ""}`}
                  onClick={() => setCurlMode("cloudflare")}
                  type="button"
                >
                  Cloudflare
                </button>
              </div>
            </div>

            <label className="flex flex-col gap-1 text-sm font-medium">
              Project ID
              <input
                className="input font-mono text-sm"
                onChange={(event) => setRequestProjectId(event.target.value)}
                placeholder="project-id"
                type="text"
                value={requestProjectId}
              />
            </label>

            {curlMode === "cloudflare" && (
              <div className="grid gap-3 md:grid-cols-2">
                <label className="flex flex-col gap-1 text-sm font-medium">
                  Client ID
                  <input
                    autoComplete="off"
                    className="input font-mono text-sm"
                    name="qdash-cloudflare-access-client-id"
                    onChange={(event) => setCfAccessClientId(event.target.value)}
                    placeholder="cloudflare-client-id"
                    spellCheck={false}
                    type="text"
                    value={cfAccessClientId}
                  />
                </label>
                <div className="flex flex-col gap-1">
                  <label htmlFor="cf-access-client-secret" className="text-sm font-medium">
                    Client Secret
                  </label>
                  <PasswordField
                    id="cf-access-client-secret"
                    autoComplete="new-password"
                    name="qdash-cloudflare-access-client-secret"
                    onChange={(event) => setCfAccessClientSecret(event.target.value)}
                    placeholder="cloudflare-client-secret"
                    spellCheck={false}
                    value={cfAccessClientSecret}
                    visible={showCfSecret}
                    onVisibleChange={setShowCfSecret}
                    toggleLabel="Show client secret"
                    inputClassName="font-mono text-sm"
                  />
                </div>
              </div>
            )}

            <div className="relative">
              <div className="mockup-code overflow-x-auto pr-28 text-sm">
                <pre className="whitespace-pre-wrap break-all sm:whitespace-pre sm:break-normal">
                  <code>curl \</code>
                </pre>
                {curlDisplayHeaders.map((header) => (
                  <pre
                    className="whitespace-pre-wrap break-all sm:whitespace-pre sm:break-normal"
                    key={header}
                  >
                    <code> {header} \</code>
                  </pre>
                ))}
                <pre className="whitespace-pre-wrap break-all sm:whitespace-pre sm:break-normal">
                  <code>
                    {" "}
                    {apiUrl}
                    {TEST_PATH}
                  </code>
                </pre>
              </div>
              <div className="absolute right-2 top-2 flex gap-2">
                <button
                  className={`btn btn-xs sm:btn-sm ${testResult?.status === "success" ? "btn-success" : "btn-ghost"}`}
                  disabled={isTestingCurl}
                  onClick={handleRunCurl}
                  type="button"
                >
                  {isTestingCurl ? (
                    <Loader2 data-icon="inline-start" className="animate-spin" />
                  ) : (
                    <Play data-icon="inline-start" />
                  )}
                  <span className="hidden sm:inline">Run</span>
                </button>
                <button
                  className={`btn btn-xs sm:btn-sm ${copiedCurl ? "btn-success" : "btn-ghost"}`}
                  onClick={handleCopyCurl}
                  aria-label="Copy curl command"
                  type="button"
                >
                  <CopyFeedbackIcon copied={copiedCurl} tone="current" data-icon="inline-start" />
                  <span className="hidden sm:inline">{copiedCurl ? "Copied!" : "Copy"}</span>
                </button>
              </div>
            </div>
            {testResult && (
              <div className="flex flex-col gap-2">
                <div
                  className={`alert py-2 text-sm ${
                    testResult.status === "success" ? "alert-success" : "alert-error"
                  }`}
                >
                  <span>{testResult.message}</span>
                </div>
                <div className="relative">
                  <div className="mockup-code max-h-72 overflow-auto pr-24 text-sm">
                    <pre className="whitespace-pre-wrap break-all sm:break-normal">
                      <code>{testResult.responseBody}</code>
                    </pre>
                  </div>
                  <button
                    className={`btn btn-xs absolute right-2 top-2 sm:btn-sm ${
                      copiedResponse ? "btn-success" : "btn-ghost"
                    }`}
                    onClick={handleCopyResponse}
                    aria-label="Copy response"
                    type="button"
                  >
                    <CopyFeedbackIcon
                      copied={copiedResponse}
                      tone="current"
                      data-icon="inline-start"
                    />
                    <span className="hidden sm:inline">{copiedResponse ? "Copied!" : "Copy"}</span>
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="alert alert-info">
            <Info className="h-6 w-6 shrink-0" />
            <div>
              <p className="font-medium">Keep your token secure</p>
              <p className="text-sm">
                This token provides full access to your account. Do not share it publicly.
              </p>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
