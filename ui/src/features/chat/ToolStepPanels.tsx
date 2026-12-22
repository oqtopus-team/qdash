import { AppLink } from "@/components/ui/AppLink";
import type { ToolClassification, ToolEvaluation } from "@/types/agentChat";

/**
 * What a tool step shows under its row beside its details: which model judged a plot, and what
 * a classifier answered.
 */

/** Which model judged a plot and, on request, exactly what it was sent. */
export function EvaluationPanel({ evaluation }: { evaluation: ToolEvaluation }) {
  return (
    <div className="mt-1.5 text-xs text-base-content/60">
      <div>
        Judged by{" "}
        <span className="font-mono text-base-content/75">
          {evaluation.model ?? "the conversation model"}
        </span>
        {evaluation.fallback && (
          <span className="text-warning/80"> · fallback, no calibration VLM configured</span>
        )}
        {evaluation.runId && (
          <>
            {" · "}
            <AppLink href={`/evaluations/${evaluation.runId}`} className="link link-hover">
              recorded as an evaluation
            </AppLink>
          </>
        )}
      </div>
      <details className="mt-1">
        <summary className="cursor-pointer select-none text-base-content/50 hover:text-base-content/80">
          What the model saw
        </summary>
        <pre className="mt-1 max-h-80 overflow-auto whitespace-pre-wrap rounded-md bg-base-200/60 p-2 font-mono text-xs leading-relaxed text-base-content/70">
          {evaluation.prompt}
        </pre>
      </details>
    </div>
  );
}

const OUTCOME_BADGE: Record<ToolClassification["outcome"], { label: string; className: string }> = {
  classified: { label: "Classified", className: "badge-success" },
  ambiguous: { label: "Unclear", className: "badge-warning" },
  failed: { label: "No answer", className: "badge-error" },
};

const percent = (value: number) => `${Math.round(value * 100)}%`;

/** What the classifier answered, which model it was, and on request every category's share. */
export function ClassificationPanel({ classification }: { classification: ToolClassification }) {
  const badge = OUTCOME_BADGE[classification.outcome];
  const { category, probability, margin, probabilities, reason } = classification;
  return (
    <div className="mt-1.5 text-xs text-base-content/60" data-testid="classification-panel">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
        <span className={`badge badge-soft badge-xs ${badge.className}`}>{badge.label}</span>
        {/* A clear answer names its category in the row title; an unclear one only here. */}
        {category && classification.outcome === "ambiguous" && (
          <span>
            leaning <span className="font-mono text-base-content/80">{category}</span>
          </span>
        )}
        {probability !== undefined && (
          <span className="tabular-nums">
            {percent(probability)}
            {margin !== undefined && <>, lead {percent(margin)}</>}
          </span>
        )}
        <span>
          · by <span className="font-mono text-base-content/75">{classification.classifier}</span>
        </span>
      </div>
      {classification.outcome === "failed" && reason && (
        <p className="mt-0.5 text-base-content/55">The classifier gave no answer: {reason}.</p>
      )}
      {probabilities && probabilities.length > 1 && (
        <details className="mt-1">
          <summary className="cursor-pointer select-none text-base-content/50 hover:text-base-content/80">
            All categories
          </summary>
          <ul className="mt-1 space-y-0.5">
            {probabilities.map((entry) => (
              <li
                key={entry.category}
                className="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)_3rem] items-center gap-2"
              >
                <span className="truncate font-mono text-base-content/70">{entry.category}</span>
                <progress
                  className="progress progress-neutral h-1.5"
                  value={Math.round(entry.probability * 100)}
                  max={100}
                  aria-label={`${entry.category} probability`}
                />
                <span className="text-right tabular-nums">{percent(entry.probability)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
