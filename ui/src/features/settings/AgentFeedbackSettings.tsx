import { useId, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  getGetAgentFeedbackPolicyQueryKey,
  useGetAgentFeedbackPolicy,
  useUpdateAgentFeedbackPolicy,
} from "@/client/forum/forum";
import { useToast } from "@/components/ui/Toast";
import { useProject } from "@/contexts/ProjectContext";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import type { AgentFeedbackPolicyResponse } from "@/schemas";

type FeedbackMode = AgentFeedbackPolicyResponse["user_mode"];

const MODES: readonly { value: FeedbackMode; title: string; detail: string }[] = [
  {
    value: "off",
    title: "Off",
    detail: "Hide qdash_give_feedback from your agents and refuse their reports",
  },
  {
    value: "ask",
    title: "Ask before posting",
    detail:
      "Show you each report to approve; a client that cannot ask returns a draft you can post yourself",
  },
  {
    value: "auto",
    title: "Auto-post",
    detail: "Let your agents post without asking, also from clients that cannot ask",
  },
];

/** Radio choice of the user's mode; saved explicitly, so Auto-post is read before it applies. */
function AgentFeedbackForm({ policy }: { policy: AgentFeedbackPolicyResponse }) {
  const id = useId();
  const queryClient = useQueryClient();
  const toast = useToast();
  // Null until edited, so the choice follows the saved mode.
  const [edited, setEdited] = useState<FeedbackMode | null>(null);
  const updateMutation = useUpdateAgentFeedbackPolicy();
  const selected = edited ?? policy.user_mode;

  const save = async () => {
    try {
      await updateMutation.mutateAsync({ data: { mode: selected } });
      await queryClient.invalidateQueries({ queryKey: getGetAgentFeedbackPolicyQueryKey() });
      setEdited(null);
      toast.success("Agent feedback mode saved");
    } catch {
      // The alert renders the mutation error.
    }
  };

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <fieldset className="fieldset">
        <legend className="fieldset-legend">Agent feedback mode</legend>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
          {MODES.map(({ value, title, detail }) => (
            <label
              key={value}
              className="choice-field gap-3 rounded-[var(--radius-field)] border border-base-300 p-3"
            >
              <input
                type="radio"
                name={`${id}-mode`}
                className="radio radio-sm"
                value={value}
                checked={selected === value}
                disabled={updateMutation.isPending}
                onChange={() => setEdited(value)}
              />
              <span>
                <span className="block font-medium">{title}</span>
                <span className="block text-xs text-base-content/80">{detail}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>
      <div role="status">
        {selected === "auto" && (
          <div className="alert alert-warning alert-soft text-sm">
            <span>
              Your agents&apos; reports are posted automatically to this project&apos;s Forum, where
              all project members can read them, and trigger the project&apos;s Slack notification
              for new Forum threads.
            </span>
          </div>
        )}
      </div>
      {updateMutation.isError && (
        <div role="alert" className="alert alert-error text-sm">
          <span>
            {getApiErrorMessage(updateMutation.error, "Failed to save the agent feedback mode")}
          </span>
        </div>
      )}
      <div>
        <button
          type="submit"
          className="btn btn-primary btn-sm"
          disabled={selected === policy.user_mode || updateMutation.isPending}
        >
          Save
        </button>
      </div>
    </form>
  );
}

/** Whether the user's own agents may post feedback about QDash in the current project. */
export function AgentFeedbackSettings() {
  const { projectId } = useProject();
  const policyQuery = useGetAgentFeedbackPolicy({ query: { enabled: Boolean(projectId) } });
  const policy = policyQuery.data?.data;

  return (
    <section className="card bg-base-200 shadow-sm" aria-labelledby="agent-integration-feedback">
      <div className="card-body gap-4">
        <h2 id="agent-integration-feedback" className="card-title">
          Agent feedback
        </h2>
        <p className="text-sm text-base-content/80">
          Agents can report problems with QDash itself as Forum threads. This choice covers your own
          agents in the current project; other members make their own.
        </p>
        {policy && !policy.deployment_enabled && (
          <div role="note" className="alert alert-info alert-soft text-sm">
            <span>
              Agent feedback is disabled by this deployment (<code>QDASH_MCP_FEEDBACK=0</code>).
              Your choice applies once an operator enables it.
            </span>
          </div>
        )}
        {policy ? (
          <AgentFeedbackForm key={projectId} policy={policy} />
        ) : policyQuery.isError ? (
          <div role="alert" className="alert alert-error text-sm">
            <span>
              {getApiErrorMessage(policyQuery.error, "Failed to load the agent feedback mode")}
            </span>
          </div>
        ) : (
          <p className="text-sm text-base-content/80">Loading agent feedback mode…</p>
        )}
      </div>
    </section>
  );
}
