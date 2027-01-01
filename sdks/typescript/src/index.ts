/**
 * `@oqtopus-team/qdash-sdk`: the QDash API from TypeScript, with calibration, workflow and
 * dashboard helpers, modelled on the Python `qdash.sdk`.
 *
 * The SDK is self-contained: it does not depend on `@oqtopus-team/qdash-client`. A `QDash`
 * session holds the configuration, authentication and project: `new QDash(config)`,
 * `QDash.fromEnv()` or `await QDash.fromProfile()` (the TOML config file shared with the
 * Python SDK). `qdash.api` is the client of the whole API, generated from its OpenAPI document
 * with Fern; its types are in the `QDashApi` namespace. On top of it, `qdash.chip(chipId)`
 * validates (`validateCalibration`) or dispatches (`calibrate`) a calibration;
 * `qdash.workflows` lists, reads and runs the project's registered workflows;
 * `qdash.calibrationRuns` works with whole specs; `qdash.scripts` and `qdash.dashboards` save
 * metric scripts and custom dashboards defined with `Script` and `Dashboard`;
 * `qdash.taskResults` combines task-result reads, such as `compareLatest`, `evidence` and `summarize`;
 * `qdash.run(executionId)` follows any dispatched run.
 */
export { QDash } from "./session.js";
export type {
  QDashCallOptions,
  QDashFactoryOptions,
  QDashFetchOptions,
  QDashQueryValue,
  QDashRequestOptions,
  QDashSessionOptions,
} from "./session.js";
export {
  DEFAULT_PROFILE,
  INI_CONFIG_DEPRECATION_CODE,
  QDashConfig,
  defaultConfigPath,
  legacyConfigPath,
} from "./config.js";
export type { QDashConfigOptions } from "./config.js";
export { QDashApiClient, QDashApi } from "./_generated/index.js";
export type { BaseClientOptions, BaseRequestOptions } from "./_generated/index.js";
export {
  ApiError,
  ApiTimeoutError,
  QDashApiError,
  QDashAuthError,
  QDashConfigError,
  QDashConflictError,
  QDashNotFoundError,
  QDashPreflightError,
  QDashResultUnknownError,
  QDashTimeoutError,
  QDashTransportError,
  QDashValidationError,
} from "./errors.js";
export type { QDashErrorOptions } from "./errors.js";
export { CalibrationRun, Chip, CalibrationSpecRun, CalibrationRuns } from "./calibration-runs.js";
export type {
  CalibrationRunLaunchOptions,
  CalibrationRunRecording,
  CalibrationSpecInput,
  CalibrationRunTarget,
} from "./calibration-runs.js";
export { Workflow, WorkflowRun, Workflows } from "./workflows.js";
export type { WorkflowRunOptions } from "./workflows.js";
export {
  Dashboard,
  Dashboards,
  MetricScriptError,
  SavedDashboard,
  SavedScript,
  Script,
  ScriptMetric,
  Scripts,
} from "./dashboards.js";
export type {
  DashboardOptions,
  MetricPanelOptions,
  PanelOptions,
  ParamValue,
  PeriodInput,
  ScriptOptions,
  Visibility,
} from "./dashboards.js";
export { COMPARE_LATEST_DEFAULT_ROWS, COMPARE_LATEST_MAX_ROWS, TaskResults } from "./results.js";
export type {
  CompareLatestOptions,
  ComparedTaskResults,
  OutputParameterChange,
  TaskResultComparison,
} from "./results.js";
export {
  SUMMARIZE_DEFAULT_ROWS,
  SUMMARIZE_MAX_PAGES,
  SUMMARIZE_MAX_ROWS,
  SUMMARIZE_PAGE_SIZE,
} from "./summary.js";
export type {
  TaskResultCounts,
  TaskResultSummary,
  TaskResultSummaryDiagnostic,
  TaskResultSummaryDiagnosticCode,
  TaskResultSummaryFilters,
  TaskResultSummaryOptions,
} from "./summary.js";
export { COOLDOWN_NOT_ASSOCIATED } from "./evidence.js";
export type {
  CooldownContext,
  ExecutionContext,
  StoredOutput,
  TargetContext,
  TaskResultContext,
  TaskResultEvidence,
  TaskResultEvidenceOptions,
} from "./evidence.js";
export { Run, runStatus } from "./runs.js";
export type { RunResult, WaitOptions } from "./runs.js";
export {
  barrier,
  bringUp,
  calibrationDefinitionsSource,
  calibrationSpec,
  calibrationStep,
  configureAll,
  couplingTargets,
  filterByMetric,
  filterByStatus,
  generateCRSchedule,
  muxTargets,
  oneQubit,
  qubitTargets,
  SPEC_VERSION,
  STEP_TYPES,
  sweep,
  taskCall,
  twoQubit,
} from "./calibration.js";
export type {
  BarrierFields,
  BringUpFields,
  CalibrationDefinitions,
  CalibrationOptions,
  CalibrationStep,
  CalibrationStepFields,
  CalibrationStepType,
  ConfigureAllFields,
  FilterByMetricFields,
  FilterByStatusFields,
  GenerateCRScheduleFields,
  MuxTargetOptions,
  OneQubitExecutionMode,
  OneQubitFields,
  OneQubitStepExecutionMode,
  SpecVersion,
  SweepBuilders,
  SweepDeclaration,
  TaskCallFields,
  TwoQubitExecutionMode,
  TwoQubitFields,
} from "./calibration.js";
export type {
  CalibrationSpec,
  CalibrationSpecStepsItem,
  ChipMetricsResponse,
  CooldownResponse,
  CouplingResponse,
  DashboardPanelModel,
  DashboardResponse,
  ExecuteFlowResponse,
  ExecuteCalibrationRunResponse,
  ExecutionResponseDetail,
  FlowSummary,
  GetFlowResponse,
  MetricInfo,
  MetricScriptPanelConfig,
  MetricScriptResponse,
  MetricScriptSummary,
  MetricScriptValidateResponse,
  MetricValue,
  OneQubitStep,
  ParameterModel,
  CalibrationCatalogResponse,
  CalibrationSpecProblem,
  CalibrationSpecTargets,
  QubitResponse,
  Task,
  TaskCall,
  TaskHistoryResponse,
  TaskResultListItem,
  TaskResultListResponse,
  TaskResultResponse,
  TimeSeriesData,
  ValidateCalibrationSpecResponse,
} from "./types.js";
