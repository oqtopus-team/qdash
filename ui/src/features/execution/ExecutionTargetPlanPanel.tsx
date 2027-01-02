import { type ReactNode, useId, useState } from "react";

import { ChevronLeft, ChevronRight } from "lucide-react";

import { QubitTile } from "@/components/ui/QubitTile";

import { pluralize } from "./agentSessionDisplay";
import type { ExcludedReasonGroup, StepTargetPlan } from "./executionTargetPlan";

const PREVIEW_COUNT = 12;
const PAGE_SIZE = 50;
/** A reason can name its own target, so a large chip may record a different one for each. */
const REASON_PAGE_SIZE = 10;
const MAX_FACTS = 8;

/** `q12` and `12` find qubits, and couplings on one, from 12 on; `0-1` finds a coupling. */
function matchesQuery(target: string, query: string): boolean {
  if (query.includes("-")) return target.startsWith(query);
  return target.split("-").some((qid) => qid.startsWith(query));
}

/** Previous and next page buttons of the list `label` names. */
function Pager({
  label,
  page,
  lastPage,
  onPageChange,
}: {
  label: string;
  page: number;
  lastPage: number;
  onPageChange: (page: number) => void;
}) {
  return (
    <div className="join">
      <button
        type="button"
        className="btn btn-xs btn-square join-item"
        aria-label={`Previous page of ${label}`}
        disabled={page === 0}
        onClick={() => onPageChange(page - 1)}
      >
        <ChevronLeft className="h-4 w-4" aria-hidden="true" />
      </button>
      <button
        type="button"
        className="btn btn-xs btn-square join-item"
        aria-label={`Next page of ${label}`}
        disabled={page === lastPage}
        onClick={() => onPageChange(page + 1)}
      >
        <ChevronRight className="h-4 w-4" aria-hidden="true" />
      </button>
    </div>
  );
}

/** A few targets, and on demand all of them one page at a time with a filter. */
export function TargetList({ label, targets }: { label: string; targets: readonly string[] }) {
  const [isExpanded, setIsExpanded] = useState(false);
  const [filter, setFilter] = useState("");
  const [requestedPage, setPage] = useState(0);

  const query = filter.replace(/[\sq]/gi, "");
  const matches =
    isExpanded && query ? targets.filter((target) => matchesQuery(target, query)) : targets;
  const lastPage = Math.max(0, Math.ceil(matches.length / PAGE_SIZE) - 1);
  const page = Math.min(requestedPage, lastPage);
  const start = isExpanded ? page * PAGE_SIZE : 0;
  const shown = matches.slice(start, start + (isExpanded ? PAGE_SIZE : PREVIEW_COUNT));

  return (
    <div className="space-y-2">
      {isExpanded && targets.length > PAGE_SIZE && (
        <input
          type="search"
          className="input input-xs w-40"
          aria-label={`Filter ${label}`}
          placeholder="12 or 0-1"
          value={filter}
          onChange={(event) => {
            setFilter(event.target.value);
            setPage(0);
          }}
        />
      )}
      <ul aria-label={label} className="flex flex-wrap gap-1">
        {shown.map((target) => (
          <li key={target} className="flex">
            <QubitTile qid={target} />
          </li>
        ))}
      </ul>
      {matches.length === 0 && (
        <p className="text-xs text-base-content/60">No target matches the filter</p>
      )}
      {targets.length > PREVIEW_COUNT && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn btn-xs"
            aria-expanded={isExpanded}
            aria-label={isExpanded ? `Show fewer ${label}` : `Show all ${label}`}
            onClick={() => {
              setIsExpanded(!isExpanded);
              setFilter("");
              setPage(0);
            }}
          >
            {isExpanded ? "Show fewer" : `Show all ${targets.length}`}
          </button>
          {isExpanded && matches.length > 0 && (
            <span aria-live="polite" className="text-xs tabular-nums text-base-content/60">
              {start + 1}–{start + shown.length} of {matches.length}
            </span>
          )}
          {lastPage > 0 && isExpanded && (
            <Pager label={label} page={page} lastPage={lastPage} onPageChange={setPage} />
          )}
        </div>
      )}
    </div>
  );
}

function ReasonItem({ stepKey, group }: { stepKey: string; group: ExcludedReasonGroup }) {
  const [isOpen, setIsOpen] = useState(false);
  const listId = useId();
  return (
    <li>
      <button
        type="button"
        aria-expanded={isOpen}
        aria-controls={isOpen ? listId : undefined}
        className="flex w-full items-start gap-2 rounded-field px-2 py-1 text-left text-xs hover:bg-base-200"
        onClick={() => setIsOpen(!isOpen)}
      >
        <ChevronRight
          className={`mt-0.5 h-3.5 w-3.5 shrink-0 text-base-content/60 transition-transform ${isOpen ? "rotate-90" : ""}`}
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1 wrap-anywhere">{group.reason}</span>
        <span className="badge badge-ghost badge-sm shrink-0 tabular-nums">
          {group.targets.length}
        </span>
      </button>
      {isOpen && (
        <div id={listId} className="py-1 pr-2 pl-7">
          <TargetList
            label={`${stepKey} targets excluded: ${group.reason}`}
            targets={group.targets}
          />
        </div>
      )}
    </li>
  );
}

/** Why targets were left out, one line per reason that opens its targets. */
export function ExcludedReasons({
  stepKey,
  excluded,
}: Pick<StepTargetPlan, "stepKey" | "excluded">) {
  const [requestedPage, setPage] = useState(0);
  const lastPage = Math.ceil(excluded.length / REASON_PAGE_SIZE) - 1;
  const page = Math.min(requestedPage, lastPage);
  const start = page * REASON_PAGE_SIZE;
  const shown = excluded.slice(start, start + REASON_PAGE_SIZE);
  const label = `${stepKey} exclusion reasons`;
  return (
    <>
      <ul aria-label={label} className="-mx-2">
        {shown.map((group) => (
          <ReasonItem key={group.reason} stepKey={stepKey} group={group} />
        ))}
      </ul>
      {lastPage > 0 && (
        <div className="mt-1 flex items-center gap-2">
          <span aria-live="polite" className="text-xs tabular-nums text-base-content/60">
            Reasons {start + 1}–{start + shown.length} of {excluded.length}
          </span>
          <Pager label={label} page={page} lastPage={lastPage} onPageChange={setPage} />
        </div>
      )}
    </>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-base-content/60">{label}</dt>
      <dd className="text-sm wrap-anywhere">{children}</dd>
    </div>
  );
}

function PlanFacts({ plan }: { plan: StepTargetPlan }) {
  const { batchHints, orderingGroupCount } = plan;
  const settings = plan.metadata.slice(0, MAX_FACTS);
  const largestHints = batchHints?.slice(0, 3).map(([hint, count]) => `${hint} ×${count}`) ?? [];
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-4">
      <Fact label="Planner">{plan.planner ?? "Not recorded"}</Fact>
      {plan.directionality && <Fact label="Directionality">{plan.directionality}</Fact>}
      <Fact label="Ordering groups">
        {orderingGroupCount === null
          ? "None, any order"
          : `${pluralize(orderingGroupCount, "group")} in sequence`}
      </Fact>
      {batchHints && batchHints.length > 0 && (
        <Fact label="Batch hints">
          {pluralize(batchHints.length, "hint")}{" "}
          <span className="text-xs text-base-content/60">
            {largestHints.join(", ")}
            {batchHints.length > largestHints.length && ", …"}
          </span>
        </Fact>
      )}
      {settings.map(([name, value]) => (
        <Fact key={name} label={name.replace(/_/g, " ")}>
          {value}
        </Fact>
      ))}
      {plan.metadata.length > MAX_FACTS && (
        <Fact label="More settings">{plan.metadata.length - MAX_FACTS} in the execution note</Fact>
      )}
    </dl>
  );
}

function StepPlan({ plan, startsOpen }: { plan: StepTargetPlan; startsOpen: boolean }) {
  const [isOpen, setIsOpen] = useState(startsOpen);
  const { stepKey, selected, excludedCount } = plan;
  return (
    <details
      className="collapse collapse-arrow rounded-box border border-base-300"
      open={isOpen}
      onToggle={(event) => setIsOpen(event.currentTarget.open)}
    >
      <summary className="collapse-title flex min-h-0 flex-wrap items-center gap-2 py-3 text-sm">
        <span className="min-w-0 font-medium wrap-anywhere">{stepKey}</span>
        <span className="badge badge-soft badge-success badge-sm tabular-nums">
          {selected.length} selected
        </span>
        {excludedCount > 0 && (
          <span className="badge badge-outline badge-sm tabular-nums">
            {excludedCount} excluded
          </span>
        )}
      </summary>
      {/* A run can hold many steps, so a closed one keeps its targets out of the page. */}
      {isOpen && (
        <div className="collapse-content space-y-4">
          <PlanFacts plan={plan} />
          <section>
            <h3 className="mb-1 text-xs text-base-content/60">
              Selected targets ({selected.length})
            </h3>
            {selected.length > 0 ? (
              <TargetList label={`${stepKey} selected targets`} targets={selected} />
            ) : (
              <p className="text-sm">No target was left to run.</p>
            )}
          </section>
          {excludedCount > 0 && (
            <section>
              <h3 className="mb-1 text-xs text-base-content/60">
                Excluded targets ({excludedCount})
              </h3>
              <ExcludedReasons stepKey={stepKey} excluded={plan.excluded} />
            </section>
          )}
        </div>
      )}
    </details>
  );
}

/**
 * Which targets each step of the execution ran on, which it left out and why. Renders nothing for
 * an execution without a recorded plan. Lists open a few targets at a time, because a plan can name
 * every qubit of a large chip.
 */
export function ExecutionTargetPlanPanel({ plans }: { plans: readonly StepTargetPlan[] }) {
  const headingId = useId();
  if (plans.length === 0) return null;
  return (
    <section aria-labelledby={headingId} className="card bg-base-100 p-6">
      <h2 id={headingId} className="text-sm font-medium">
        Target Plan
      </h2>
      <p className="mt-1 mb-3 text-xs text-base-content/60">
        The targets the planner chose for each step before it ran.
      </p>
      <div className="space-y-2">
        {plans.map((plan) => (
          <StepPlan key={plan.stepKey} plan={plan} startsOpen={plans.length === 1} />
        ))}
      </div>
    </section>
  );
}
