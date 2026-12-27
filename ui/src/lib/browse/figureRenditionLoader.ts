import { getTaskResultFigure } from "@/client/task-result/task-result";
import { FigurePreviewCache } from "@/lib/browse/figureRenditionCache";
import { pinnedProjectRequest } from "@/lib/browse/scope";
import { getApiErrorStatus } from "@/lib/utils/apiError";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";

/**
 * Blob requests have no timeout of their own, and one that hangs would hold one of the cache's
 * few request slots until the page is reloaded.
 */
const FIGURE_TIMEOUT_MS = 15_000;

/**
 * The figure images of every browsing view, kept across visits until the project or session
 * changes.
 */
export const figurePreviewCache = new FigurePreviewCache({
  fetchFigure: async ({ taskId, figureIndex, variant }, signal, projectId) => {
    // The demo snapshot records no resized figures; asking for them would only log failures.
    if (IS_DEMO_MODE) return null;
    const request = { timeout: FIGURE_TIMEOUT_MS };
    try {
      const response = await getTaskResultFigure(
        taskId,
        figureIndex,
        { variant },
        projectId ? pinnedProjectRequest(projectId, request) : request,
        signal,
      );
      return response.data;
    } catch (error) {
      if (getApiErrorStatus(error) === 404) return null;
      throw error;
    }
  },
});
