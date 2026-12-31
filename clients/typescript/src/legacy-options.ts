import type { getQDashAPI } from "./generated/api.js";

import type {
  ExecutionGraphResponse,
  ExecutionResponseDetail,
  GetExecutionGraphParams,
  GetExecutionParams,
} from "./models.js";
import type { QDashRequestOptions } from "./orval-request.js";

type GeneratedApi = ReturnType<typeof getQDashAPI>;

/**
 * Operations that took `(executionId, options?)` before they had query parameters. Both forms are
 * accepted: without the older one, a caller's `signal` or `timeout` would be sent as a query.
 */
interface ExecutionReads {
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
}

export type QDashApi = Omit<GeneratedApi, keyof ExecutionReads> & ExecutionReads;

/** Splits the arguments after the ID into query parameters, known by `queryKey`, and options. */
function splitArguments<Params extends object>(
  queryKey: keyof Params & string,
  second: Params | QDashRequestOptions | undefined,
  options: QDashRequestOptions | undefined,
): [Params | undefined, QDashRequestOptions | undefined] {
  const isParams = (value: object): value is Params =>
    options !== undefined || queryKey in value || Object.keys(value).length === 0;
  if (second == null || isParams(second)) return [second ?? undefined, options];
  return [undefined, second];
}

/** Lets the execution reads be called in their older form as well. */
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
        ...splitArguments<GetExecutionParams>("include_tasks", second, options),
      ),
    getExecutionGraph: (
      executionId: string,
      second?: GetExecutionGraphParams | QDashRequestOptions,
      options?: QDashRequestOptions,
    ) =>
      api.getExecutionGraph(
        executionId,
        ...splitArguments<GetExecutionGraphParams>("include_qids", second, options),
      ),
  };
}
