import type { getQDashAPI } from "./generated/api.js";

import type {
  CalibrationRunStateResponse,
  ExecutionGraphResponse,
  ExecutionResponseDetail,
  GetCalibrationSessionRunParams,
  GetExecutionGraphParams,
  GetExecutionParams,
} from "./models.js";
import type { QDashRequestOptions } from "./orval-request.js";

type GeneratedApi = ReturnType<typeof getQDashAPI>;

/**
 * Operations that took their IDs and `options?` before they had query parameters. Both forms are
 * accepted: without the older one, a caller's `signal` or `timeout` would be sent as a query.
 */
interface LegacyReads {
  getExecution(
    executionId: string,
    params?: GetExecutionParams,
    options?: QDashRequestOptions,
  ): Promise<ExecutionResponseDetail>;
  getExecution(
    executionId: string,
    options?: QDashRequestOptions,
  ): Promise<ExecutionResponseDetail>;
  getExecutionGraph(
    executionId: string,
    params?: GetExecutionGraphParams,
    options?: QDashRequestOptions,
  ): Promise<ExecutionGraphResponse>;
  getExecutionGraph(
    executionId: string,
    options?: QDashRequestOptions,
  ): Promise<ExecutionGraphResponse>;
  getCalibrationSessionRun(
    calibrationSessionId: string,
    runId: string,
    params?: GetCalibrationSessionRunParams,
    options?: QDashRequestOptions,
  ): Promise<CalibrationRunStateResponse>;
  getCalibrationSessionRun(
    calibrationSessionId: string,
    runId: string,
    options?: QDashRequestOptions,
  ): Promise<CalibrationRunStateResponse>;
}

export type QDashApi = Omit<GeneratedApi, keyof LegacyReads> & LegacyReads;

/** Splits the arguments after the IDs into query parameters, known by `queryKeys`, and options. */
function splitArguments<Params extends object>(
  queryKeys: readonly (keyof Params & string)[],
  second: Params | QDashRequestOptions | undefined,
  options: QDashRequestOptions | undefined,
): [Params | undefined, QDashRequestOptions | undefined] {
  const isParams = (value: object): value is Params =>
    options !== undefined ||
    queryKeys.some((key) => key in value) ||
    Object.keys(value).length === 0;
  if (second == null || isParams(second)) return [second ?? undefined, options];
  return [undefined, second];
}

/** Lets these reads be called in their older form as well. */
export function acceptLegacyOptions(api: GeneratedApi): QDashApi {
  return {
    ...api,
    getExecution: (
      executionId: string,
      second?: GetExecutionParams | QDashRequestOptions,
      options?: QDashRequestOptions,
    ) =>
      api.getExecution(
        executionId,
        ...splitArguments<GetExecutionParams>(
          ["include_tasks", "include_run_progress"],
          second,
          options,
        ),
      ),
    getExecutionGraph: (
      executionId: string,
      second?: GetExecutionGraphParams | QDashRequestOptions,
      options?: QDashRequestOptions,
    ) =>
      api.getExecutionGraph(
        executionId,
        ...splitArguments<GetExecutionGraphParams>(["include_qids"], second, options),
      ),
    getCalibrationSessionRun: (
      calibrationSessionId: string,
      runId: string,
      second?: GetCalibrationSessionRunParams | QDashRequestOptions,
      options?: QDashRequestOptions,
    ) =>
      api.getCalibrationSessionRun(
        calibrationSessionId,
        runId,
        ...splitArguments<GetCalibrationSessionRunParams>(["include_figures"], second, options),
      ),
  };
}
