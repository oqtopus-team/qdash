import { SkeletonChart, SkeletonTable } from "./index";

/**
 * Skeleton for Execution page (list view)
 */
export function ExecutionPageSkeleton() {
  return (
    <div className="w-full min-h-screen bg-base-100/50 px-3 sm:px-6 py-4 sm:py-8">
      <div className="max-w-[1800px] mx-auto">
        <div className="flex justify-between items-center mb-6">
          <div>
            <div className="skeleton h-8 w-48 mb-2" />
            <div className="skeleton h-4 w-72" />
          </div>
          <div className="flex gap-2">
            <div className="skeleton h-10 w-28 rounded-lg" />
            <div className="skeleton h-10 w-28 rounded-lg" />
          </div>
        </div>

        <div className="flex gap-4 mb-6">
          <div className="skeleton h-10 w-48 rounded-lg" />
          <div className="skeleton h-10 w-36 rounded-lg" />
          <div className="skeleton h-10 w-36 rounded-lg" />
        </div>

        <SkeletonTable rows={8} columns={6} />
      </div>
    </div>
  );
}

/**
 * Skeleton for Metrics page
 */
export function MetricsPageSkeleton() {
  return (
    <div className="w-full min-h-screen bg-base-100/50 px-3 sm:px-6 py-4 sm:py-8">
      <div className="max-w-[1800px] mx-auto">
        <div className="flex justify-between items-center mb-6">
          <div>
            <div className="skeleton h-8 w-44 mb-2" />
            <div className="skeleton h-4 w-60" />
          </div>
          <div className="flex gap-2">
            <div className="skeleton h-10 w-24 rounded-lg" />
            <div className="skeleton h-10 w-24 rounded-lg" />
          </div>
        </div>

        <div className="flex w-fit gap-1 mb-6 rounded-field bg-base-200 p-1">
          <div className="skeleton h-10 w-20 rounded-field" />
          <div className="skeleton h-10 w-24 rounded-field" />
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="card bg-base-200 shadow-sm">
              <div className="card-body p-4">
                <div className="skeleton h-5 w-1/2 mb-3" />
                <div className="skeleton h-48 w-full rounded-lg" />
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * Skeleton for Chip page
 */
export function ChipPageSkeleton() {
  return (
    <div className="w-full min-h-screen bg-base-100/50 px-3 sm:px-6 py-4 sm:py-8">
      <div className="max-w-[1800px] mx-auto">
        <div className="flex justify-between items-center mb-6">
          <div>
            <div className="skeleton h-8 w-36 mb-2" />
            <div className="skeleton h-4 w-48" />
          </div>
          <div className="flex gap-2">
            <div className="skeleton h-10 w-28 rounded-lg" />
          </div>
        </div>

        <div className="flex w-fit gap-1 mb-6 rounded-field bg-base-200 p-1">
          <div className="skeleton h-10 w-20 rounded-field" />
          <div className="skeleton h-10 w-24 rounded-field" />
          <div className="skeleton h-10 w-24 rounded-field" />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
          {Array.from({ length: 8 }).map((_, i) => (
            <div key={i} className="card bg-base-200 shadow-sm">
              <div className="card-body p-4">
                <div className="flex items-center gap-2 mb-3">
                  <div className="skeleton h-6 w-6 rounded-full" />
                  <div className="skeleton h-4 w-3/5" />
                </div>
                <div className="skeleton h-3.5 w-4/5 mb-2" />
                <div className="skeleton h-3.5 w-1/2" />
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * Skeleton for Analysis page
 */
export function AnalysisPageSkeleton() {
  return (
    <div className="w-full min-h-screen bg-base-100/50 px-3 sm:px-6 py-4 sm:py-8">
      <div className="max-w-[1400px] mx-auto space-y-4 sm:space-y-8">
        <div className="flex justify-between items-center">
          <div>
            <div className="skeleton h-8 w-44 mb-2" />
            <div className="skeleton h-4 w-68" />
          </div>
        </div>

        <div className="flex w-fit max-w-full gap-1 overflow-hidden rounded-field bg-base-200 p-1">
          <div className="skeleton h-10 w-24 shrink-0 rounded-field" />
          <div className="skeleton h-10 w-24 shrink-0 rounded-field" />
          <div className="skeleton h-10 w-16 shrink-0 rounded-field" />
          <div className="skeleton h-10 w-28 shrink-0 rounded-field" />
        </div>

        <div className="card bg-base-200 shadow-sm p-4">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="skeleton h-10 w-full rounded-lg" />
            <div className="skeleton h-10 w-full rounded-lg" />
            <div className="skeleton h-10 w-full rounded-lg" />
          </div>
        </div>

        <SkeletonChart height={400} />
      </div>
    </div>
  );
}

/**
 * Skeleton for Workflow list page
 */
export function WorkflowListPageSkeleton() {
  return (
    <div className="container mx-auto p-3 sm:p-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 mb-4 sm:mb-6">
        <div className="skeleton h-8 w-40" />
        <div className="skeleton h-10 w-28 rounded-lg" />
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        {Array.from({ length: 6 }).map((_, i) => (
          <div key={i} className="card bg-base-100 shadow-sm">
            <div className="card-body p-4 sm:p-6">
              <div className="skeleton h-6 w-3/4 mb-2" />
              <div className="skeleton h-4 w-full mb-4" />
              <div className="divider my-2" />
              <div className="space-y-2">
                <div className="skeleton h-3 w-2/3" />
                <div className="skeleton h-3 w-1/2" />
                <div className="skeleton h-3 w-3/4" />
              </div>
              <div className="flex gap-1 mt-2">
                <div className="skeleton h-5 w-12 rounded-full" />
                <div className="skeleton h-5 w-16 rounded-full" />
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * Skeleton for Workflow editor page (edit/new)
 */
export function WorkflowEditorPageSkeleton() {
  return (
    <div className="flex h-full min-h-0 flex-col bg-base-300">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between px-2 sm:px-4 py-2 bg-base-200 border-b border-base-300 gap-2">
        <div className="flex items-center gap-2 sm:gap-4">
          <div className="skeleton h-8 w-8 rounded" />
          <div className="skeleton h-5 w-32" />
        </div>
        <div className="flex items-center gap-2">
          <div className="skeleton h-8 w-16 rounded-lg" />
          <div className="skeleton h-8 w-20 rounded-lg" />
          <div className="skeleton h-8 w-20 rounded-lg" />
        </div>
      </div>

      <div className="flex-1 flex overflow-hidden">
        <div className="flex-1 flex flex-col">
          <div className="flex bg-base-200 border-b border-base-300">
            <div className="skeleton h-10 w-32 m-1 rounded" />
            <div className="skeleton h-10 w-36 m-1 rounded" />
          </div>
          <div className="flex-1 skeleton rounded-none" />
        </div>
      </div>

      <div className="h-6 bg-primary" />
    </div>
  );
}

/**
 * Skeleton for Admin page
 */
export function AdminPageSkeleton() {
  return (
    <div className="w-full px-3 sm:px-6">
      <div className="skeleton h-8 w-48 mb-6" />

      <div className="tabs tabs-boxed mb-6 w-fit">
        <div className="skeleton h-10 w-20 mx-1 rounded" />
        <div className="skeleton h-10 w-20 mx-1 rounded" />
        <div className="skeleton h-10 w-20 mx-1 rounded" />
      </div>

      <div className="card bg-base-200 shadow-sm">
        <div className="card-body">
          <div className="flex justify-between items-center mb-4">
            <div className="skeleton h-6 w-32" />
            <div className="skeleton h-10 w-28 rounded-lg" />
          </div>
          <SkeletonTable rows={6} columns={5} />
        </div>
      </div>
    </div>
  );
}

/**
 * Skeleton for Editor pages (tasks/files)
 */
export function EditorPageSkeleton() {
  return (
    <div className="h-screen flex flex-col bg-base-300">
      <div className="flex items-center justify-between px-2 sm:px-4 py-2 bg-base-200 border-b border-base-300">
        <div className="flex items-center gap-2 sm:gap-4">
          <div className="skeleton h-8 w-8 rounded" />
          <div className="skeleton h-5 w-40" />
        </div>
        <div className="flex items-center gap-2">
          <div className="skeleton h-8 w-20 rounded-lg" />
          <div className="skeleton h-8 w-20 rounded-lg" />
        </div>
      </div>

      <div className="flex-1 flex overflow-hidden">
        <div className="w-64 bg-base-100 border-r border-base-300 p-4 hidden sm:block">
          <div className="skeleton h-5 w-24 mb-4" />
          <div className="space-y-2">
            {Array.from({ length: 8 }).map((_, i) => (
              <div key={i} className="flex items-center gap-2">
                <div className="skeleton h-4 w-4" />
                <div className="skeleton h-4" style={{ width: `${60 + Math.random() * 40}%` }} />
              </div>
            ))}
          </div>
        </div>

        <div className="flex-1 skeleton rounded-none" />
      </div>

      <div className="h-6 bg-primary" />
    </div>
  );
}

/**
 * Skeleton for Qubit detail page
 */
export function QubitDetailPageSkeleton() {
  return (
    <div className="w-full px-6 py-6">
      <div className="space-y-6">
        <div className="skeleton h-8 w-36 rounded-lg" />

        <div className="flex flex-col lg:flex-row justify-between gap-4">
          <div className="flex items-center gap-4">
            <div className="skeleton h-12 w-12 rounded-full" />
            <div>
              <div className="skeleton h-8 w-48 mb-2" />
              <div className="skeleton h-4 w-32" />
            </div>
          </div>
          <div className="flex gap-2">
            <div className="skeleton h-10 w-32 rounded-lg" />
            <div className="skeleton h-10 w-32 rounded-lg" />
          </div>
        </div>

        <div className="flex gap-2">
          <div className="skeleton h-10 w-28 rounded-lg" />
          <div className="skeleton h-10 w-28 rounded-lg" />
          <div className="skeleton h-10 w-20 rounded-lg" />
          <div className="skeleton h-10 w-24 rounded-lg" />
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="card bg-base-200 shadow-sm">
              <div className="card-body p-4">
                <div className="skeleton h-5 w-1/3 mb-3" />
                <div className="skeleton h-48 w-full rounded-lg" />
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * Skeleton for Execution detail page
 */
export function ExecutionDetailPageSkeleton() {
  return (
    <div className="w-full min-h-screen bg-base-100/50 px-3 sm:px-6 py-4 sm:py-8">
      <div className="max-w-[1800px] mx-auto">
        <div className="skeleton h-8 w-36 rounded-lg mb-6" />

        <div className="flex flex-col lg:flex-row justify-between gap-4 mb-6">
          <div>
            <div className="skeleton h-8 w-64 mb-2" />
            <div className="flex gap-4">
              <div className="skeleton h-5 w-32" />
              <div className="skeleton h-5 w-40" />
            </div>
          </div>
          <div className="flex gap-2">
            <div className="skeleton h-10 w-24 rounded-lg" />
            <div className="skeleton h-10 w-24 rounded-lg" />
          </div>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="card bg-base-200 shadow-sm p-4">
              <div className="skeleton h-4 w-20 mb-2" />
              <div className="skeleton h-6 w-16" />
            </div>
          ))}
        </div>

        <div className="card bg-base-200 shadow-sm">
          <div className="card-body p-4">
            <div className="flex justify-between items-center mb-4">
              <div className="skeleton h-6 w-32" />
              <div className="flex gap-2">
                <div className="skeleton h-8 w-24 rounded-lg" />
                <div className="skeleton h-8 w-24 rounded-lg" />
              </div>
            </div>
            <div className="skeleton h-96 w-full rounded-lg" />
          </div>
        </div>
      </div>
    </div>
  );
}

/**
 * Skeleton for Import page
 */
export function ImportPageSkeleton() {
  return (
    <div className="p-6 space-y-6">
      <div className="skeleton h-8 w-64"></div>
      <div className="skeleton h-4 w-96"></div>
      <div className="skeleton h-96 w-full"></div>
    </div>
  );
}

/**
 * Skeleton for Agent chat page
 */
export function ChatPageSkeleton() {
  return (
    <div className="flex h-full animate-pulse">
      <div className="w-64 bg-base-200 border-r border-base-300" />
      <div className="flex-1 bg-base-100" />
    </div>
  );
}

/**
 * Skeleton for Task results list page
 */
export function TaskResultsPageSkeleton() {
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <div className="mb-2 h-8 w-48 animate-pulse rounded bg-base-300" />
          <div className="h-4 w-80 animate-pulse rounded bg-base-300" />
        </div>
        <div className="h-6 w-24 animate-pulse rounded bg-base-300" />
      </div>
      <div className="h-24 animate-pulse rounded-lg bg-base-300" />
      <div className="h-96 animate-pulse rounded-lg bg-base-300" />
    </div>
  );
}

/**
 * Skeleton for Task result detail page
 */
export function TaskResultDetailPageSkeleton() {
  return (
    <div className="max-w-4xl mx-auto">
      <div className="flex items-center gap-3 mb-6">
        <div className="h-8 w-8 bg-base-300 rounded animate-pulse" />
        <div className="h-5 w-48 bg-base-300 rounded animate-pulse" />
        <div className="h-5 w-16 bg-base-300 rounded animate-pulse" />
      </div>
      <div className="h-24 bg-base-300 rounded-lg animate-pulse mb-4" />
      <div className="h-[220px] bg-base-300 rounded-lg animate-pulse mb-4" />
      <div className="h-32 bg-base-300 rounded-lg animate-pulse mb-4" />
      <div className="h-32 bg-base-300 rounded-lg animate-pulse" />
    </div>
  );
}

/**
 * Skeleton for Forum list page
 */
export function ForumPageSkeleton() {
  return (
    <div className="w-full min-h-screen bg-base-100/50 px-4 md:px-6 py-6 md:py-8">
      <div className="max-w-[1600px] mx-auto">
        <div className="h-8 w-48 bg-base-300 rounded animate-pulse mb-2" />
        <div className="h-4 w-96 max-w-full bg-base-300 rounded animate-pulse mb-6" />
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5 mb-4">
          {[1, 2, 3, 4, 5].map((item) => (
            <div key={item} className="h-24 bg-base-300 rounded-lg animate-pulse" />
          ))}
        </div>
        <div className="space-y-3">
          {[1, 2, 3].map((item) => (
            <div key={item} className="h-32 bg-base-300 rounded-lg animate-pulse" />
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * Skeleton for Forum new post page
 */
export function ForumNewPageSkeleton() {
  return (
    <div className="mx-auto max-w-6xl">
      <div className="mb-6 flex items-center gap-3">
        <div className="h-8 w-8 animate-pulse rounded bg-base-300" />
        <div className="h-8 w-80 max-w-full animate-pulse rounded bg-base-300" />
      </div>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_280px]">
        <div className="h-80 animate-pulse rounded-lg bg-base-300" />
        <div className="h-80 animate-pulse rounded-lg bg-base-300" />
      </div>
    </div>
  );
}

/**
 * Skeleton for Forum post detail page
 */
export function ForumDetailPageSkeleton() {
  return (
    <div className="mx-auto max-w-4xl">
      <div className="mb-6 flex items-center gap-3">
        <div className="h-8 w-8 bg-base-300 rounded animate-pulse" />
        <div className="h-5 w-56 bg-base-300 rounded animate-pulse" />
      </div>
      <div className="h-40 bg-base-300 rounded-lg animate-pulse mb-4" />
      <div className="h-28 bg-base-300 rounded-lg animate-pulse mb-4" />
      <div className="h-32 bg-base-300 rounded-lg animate-pulse" />
    </div>
  );
}

/**
 * Skeleton for Task knowledge list page
 */
export function KnowledgePageSkeleton() {
  return (
    <div className="p-6 max-w-5xl mx-auto">
      <div className="h-8 bg-base-300 rounded w-48 mb-2 animate-pulse" />
      <div className="h-4 bg-base-300 rounded w-96 mb-6 animate-pulse" />
      <div className="h-10 bg-base-300 rounded w-64 mb-4 animate-pulse" />
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
        {[1, 2, 3, 4, 5, 6].map((i) => (
          <div key={i} className="h-28 bg-base-300 rounded-lg animate-pulse" />
        ))}
      </div>
    </div>
  );
}

/**
 * Skeleton for Task knowledge detail page
 */
export function KnowledgeDetailPageSkeleton() {
  return (
    <div className="p-6 max-w-5xl mx-auto">
      <div className="flex items-center gap-3 mb-6">
        <div className="h-8 w-8 bg-base-300 rounded-full animate-pulse" />
        <div className="h-6 bg-base-300 rounded w-64 animate-pulse" />
      </div>
      <div className="space-y-4">
        {[1, 2, 3, 4].map((i) => (
          <div key={i} className="h-24 bg-base-300 rounded-lg animate-pulse" />
        ))}
      </div>
    </div>
  );
}
