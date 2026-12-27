import { getTaskResultFigure } from "@/client/task-result/task-result";
import { FigurePreviewCache } from "@/features/task-results/browse/figurePreviewCache";
import { getApiErrorStatus } from "@/lib/utils/apiError";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";

/**
 * Blob requests have no timeout of their own, and one that hangs would hold one of the cache's
 * few request slots until the page is reloaded.
 */
const FIGURE_TIMEOUT_MS = 15_000;

/** The figure images of the compact view, kept across visits until the project or session changes. */
export const figurePreviewCache = new FigurePreviewCache({
  fetchFigure: async ({ taskId, figureIndex, variant }, signal, projectId) => {
    // The demo snapshot records no resized figures; asking for them would only log failures.
    if (IS_DEMO_MODE) return null;
    try {
      const response = await getTaskResultFigure(
        taskId,
        figureIndex,
        { variant },
        {
          timeout: FIGURE_TIMEOUT_MS,
          // Pinned, so the answer belongs to the cache's scope even if the tab's project changes
          // before the request is sent.
          ...(projectId && { headers: { "X-Project-Id": projectId } }),
        },
        signal,
      );
      return response.data;
    } catch (error) {
      if (getApiErrorStatus(error) === 404) return null;
      throw error;
    }
  },
});
