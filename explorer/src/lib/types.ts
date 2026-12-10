/** Nanoseconds cross the API as decimal strings. Never parse these as Number. */
export type Nanoseconds = string;
export type QCFlag = 1 | 2 | 3 | 4 | 9;
export interface Validation {
  valid: boolean;
  errors: string[];
  warnings: string[];
  [key: string]: unknown;
}
export interface ArchiveSummary {
  id: string;
  name: string;
  path: string;
  deployment_id: string;
  start_ns: Nanoseconds | null;
  end_ns: Nanoseconds | null;
  instrument_count: number;
  channel_count: number;
  record_count: number;
  sample_count: number;
  size_bytes: number;
  format_version: string;
  validation: Validation;
}
export interface Candidate {
  path: string;
  label: string;
  size_bytes?: number;
  streams?: { key: string; label: string }[];
}
export interface Candidates {
  archives: Candidate[];
  configs: Candidate[];
  sources: Candidate[];
  truncated: boolean;
}
export interface Workspace {
  cancelled?: boolean;
  archive_root: string;
  import_root: string;
  state_root: string;
  local_launcher: boolean;
  can_choose_folders: boolean;
  can_change_roots: boolean;
}
export interface Channel {
  key: string;
  units: string | null;
  instrument_key: string;
  stream_key: string;
  standard_name?: string | null;
  long_name?: string;
  value_type: string;
  calibration: { method: string; revision: string; [key: string]: unknown } | null;
  qc: Record<string, unknown>;
  interpolation: { method: string; max_gap_seconds?: number; [key: string]: unknown };
  [key: string]: unknown;
}
export interface Stream {
  key: string;
  nominal_rate_hz: number | null;
  channels: Channel[];
  description?: string | null;
}
export interface Instrument {
  key: string;
  manufacturer: string | null;
  model: string | null;
  serial_number: string | null;
  role: string;
  streams: Stream[];
  active?: boolean;
}
export interface Coverage {
  start_ns: Nanoseconds | null;
  end_ns: Nanoseconds | null;
  count: number | null;
  untimed_count?: number | null;
  coverage_status?: 'estimated' | 'exact';
  status?: 'estimated' | 'exact' | 'unknown';
  [key: string]: unknown;
}
export interface Metadata {
  metadata_detail?: 'overview' | 'full';
  coverage_status?: 'estimated' | 'exact' | 'unknown';
  coverage_message?: string;
  qc_source?: string;
  archive: Record<string, unknown>;
  instruments: Instrument[];
  channels: Channel[];
  coverage: Record<string, Coverage>;
  streams: Record<string, Coverage>;
}
export interface SourceReference {
  segment_uuid?: string;
  record_id?: number;
  sample_id?: number;
  config_digest?: string;
  calibration_revision?: string | null;
}
export interface ProcessingPolicy {
  config_digest: string;
  calibration: Channel['calibration'];
  qc: Record<string, unknown>;
  interpolation: Channel['interpolation'];
  qc_source: 'dynamic' | 'archived' | 'unknown';
}
export interface ManualFlagRecord {
  id: string;
  start_ns: Nanoseconds;
  end_ns: Nanoseconds;
  channels: string[];
  flag: 3 | 4;
  reason: string;
  reviewer: string | null;
  created_at: string;
  updated_at: string;
  active: boolean;
}
export interface ManualFlagSnapshot {
  revision: string;
  flags: ManualFlagRecord[];
}
export interface ManualFlagInput {
  start: string;
  end: string;
  channels: string[];
  flag: 3 | 4;
  reason: string;
  reviewer?: string | null;
  expected_revision: string;
}
export interface ManualFlagHistory {
  revision: string;
  previous_revision: string;
  operation: 'create' | 'revise' | 'retract';
  at: string;
  reviewer: string | null;
  reason: string;
  before: ManualFlagRecord | null;
  after: ManualFlagRecord;
}
export interface Observation {
  manual_qc?: 3 | 4 | null;
  manual_flags?: ManualFlagRecord[];
  source_manual_flags?: ManualFlagRecord[];
  original_qc?: QCFlag | null;
  original_qc_results?: unknown;
  analysis_profile_digest?: string;
  source_qc?: QCFlag | null;
  source_qc_results?: unknown;
  output_qc?: QCFlag | null;
  output_qc_results?: Record<string, unknown>;
  analysis_context?: Record<string, unknown>;
  value_encoding?: 'decimal_integer';
  native_value_encoding?: 'decimal_integer';
  processing_policy?: ProcessingPolicy;
  source_policies?: { source_record: SourceReference; processing_policy: ProcessingPolicy }[];
  timestamp_ns: Nanoseconds | null;
  event_time_ns?: Nanoseconds | null;
  receive_time_ns?: Nanoseconds | null;
  channel_key?: string;
  channel?: string;
  value: unknown;
  display_value?: unknown;
  display_basis?: 'stored_raw' | 'recipe' | 'archive_query';
  display_qc?: 1 | 2 | 3 | 4 | 9 | null;
  native_value?: unknown;
  units: string | null;
  native_units?: string | null;
  qc: QCFlag | null;
  qc_results?: Record<string, unknown>;
  qc_evaluation_state?: string;
  status?: 'observed' | 'interpolated' | 'aggregated' | 'held' | 'stale' | 'unavailable';
  method?: string;
  reason?: string | null;
  age_seconds?: number | null;
  usable?: boolean;
  source_records?: SourceReference[];
  source_timestamps_ns?: Nanoseconds[];
  segment_uuid?: string;
  record_id?: number;
  sample_id?: number;
  calibration_revision?: string | null;
  break_before?: boolean;
  data_gap?: boolean;
  [key: string]: unknown;
}
export interface ChannelSeries {
  manual_flags_revision?: string;
  manual_flags?: ManualFlagRecord[];
  channel: string;
  display_name?: string | null;
  units: string | null;
  rows: Observation[];
  total_points: number;
  returned_points: number;
  downsampled: boolean;
  omitted_anomalies: number;
  gaps_omitted?: number;
}
export interface QueryResponse {
  manual_flags_revision?: string;
  manual_flags?: ManualFlagRecord[];
  analysis_profile_digest?: string | null;
  analysis_profile?: AnalysisProfile | null;
  mode: QueryMode;
  series: ChannelSeries[];
  max_points: number;
}
export type QueryMode = 'native' | 'at' | 'series' | 'latest';
export interface QueryRequest {
  manual_flags_revision?: string;
  analysis?: AnalysisProfile | null;
  channels: string[];
  display_values?: 'processed' | 'raw';
  start?: string;
  end?: string;
  mode: QueryMode;
  timestamp?: string;
  step_seconds?: number;
  max_points?: number;
}
export interface AnalysisSmoothing {
  method: 'none' | 'mean' | 'median' | 'lowpass';
  window_seconds?: number | null;
  alignment?: 'centered' | 'trailing';
  min_samples?: number;
  max_gap_seconds?: number | null;
  time_constant_seconds?: number | null;
  warmup_seconds?: number | null;
}
export interface AnalysisInterpolation {
  method: 'none' | 'nearest' | 'previous' | 'linear' | 'circular_linear';
  max_gap_seconds?: number | null;
  max_distance_seconds?: number | null;
  max_age_seconds?: number | null;
  allowed_qc_flags?: QCFlag[];
  period?: number;
}
export interface AnalysisFlags {
  status?: 'configured' | 'not_evaluated';
  gross_range?: { fail: [number, number]; suspect?: [number, number] | null } | null;
  rate_of_change?: { fail: number; suspect?: number | null } | null;
  flatline?: { window: number; tolerance: number; flag: 3 | 4 } | null;
}
export interface ChannelAnalysis {
  aggregation?: {
    method: 'mean' | 'median' | 'min' | 'max';
    window_seconds: number;
    alignment?: 'centered' | 'trailing';
    min_samples?: number;
  } | null;
  display_name?: string | null;
  output_units?: string | null;
  scale?: number;
  offset?: number;
  input_qc_flags?: QCFlag[];
  smoothing?: AnalysisSmoothing;
  interpolation?: AnalysisInterpolation | null;
  flags?: AnalysisFlags | null;
}
export type TransformationStage = 'transform' | 'derived';
export type TransformationParameter = number | string | number[];
export interface TransformationFormula {
  id: string;
  version: number;
  name?: string;
  description: string;
  inputs: Record<string, string>;
  output_units: string;
  input_quantities?: Record<string, string>;
  output_quantity?: string | null;
  stage?: TransformationStage;
  parameters: string[];
  available?: boolean;
  reference?: string;
}
export interface TransformationStep {
  formula: string;
  version: number;
  stage: TransformationStage;
  stream: string;
  inputs: Record<string, string>;
  output: string;
  parameters: Record<string, TransformationParameter>;
  output_units?: string | null;
  constants?: Record<string, number>;
  filter_range?: [number, number] | null;
  output_quantity?: string | null;
  input_declarations?: Record<string, { quantity: string; units?: string; evidence: string }>;
}
export interface AnalysisProfile {
  schema_version: 1;
  name: string;
  description: string;
  channels: Record<string, ChannelAnalysis>;
  transformations?: TransformationStep[];
  raw_channels?: string[];
}
export interface AnalysisProfileRevision {
  id: string;
  revision: string;
  created_at: string;
  profile: AnalysisProfile;
}
export interface PlotJob {
  processed_source_points?: number;
  job_id: string;
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  phase?: string;
  processed_points: number;
  total_points?: number;
  result?: QueryResponse;
  error?: string;
}
export interface ObservationPage {
  channel: string;
  rows: Observation[];
  next_cursor: string | null;
  has_more: boolean;
  page_size: number;
}
export interface ExportJob {
  manifest_url?: string;
  processed_source_points?: number;
  job_id: string;
  status: 'queued' | 'running' | 'complete' | 'cancelled' | 'failed';
  phase?: string;
  processed_points: number;
  error?: string;
  download_url?: string;
}
export interface ImportJob {
  id: string;
  name: string;
  status: string;
  archive_id: string | null;
  completed_sources: number;
  total_sources: number;
  record_count: number;
  warnings: string[];
  errors: string[];
  validation: Validation | null;
  sources: { path: string; stream: string; status: string; record_count: number }[];
  created_at: string;
  updated_at: string;
  phase?: string;
  provisional_record_count?: number;
  import_result?: {
    parsed_records?: number;
    rejected_records?: number;
    invalid_fields?: number;
    missing_fields?: number;
  };
  reconciliation?: { passed: boolean; records?: number; samples?: number } | null;
  scientific_acceptance?: string;
  gps_correction_applied?: boolean;
}
export interface PublisherPreflight {
  id: string;
  path: string;
  ready: boolean;
  errors: string[];
  warnings: string[];
  totals: Record<string, number>;
  clock: Record<string, unknown>;
  files: Record<string, unknown>[];
}
export interface RecordPreview {
  native_payload: string;
  native_payload_encoding: string;
  payload_truncated?: boolean;
  decoded?: unknown;
  [key: string]: unknown;
}

/** Source profiling is performed in Python. These are editable configuration suggestions. */
export interface ConfigurationField {
  name: string;
  path?: string;
  value_type: string;
  units: string | null;
  included: boolean;
  examples: string[];
  evidence: string;
}
export interface SourceMapping {
  path: string;
  stream: string;
  has_header?: boolean;
  skip_blank_lines?: boolean;
}
export interface ConfigurationStream {
  source: string;
  sources?: string[];
  source_options?: { path: string; has_header?: boolean; skip_blank_lines?: boolean }[];
  group_label?: string;
  source_count?: number;
  sampled_source_count?: number;
  instrument_key: string;
  stream_key: string;
  parser_type: 'csv' | 'jsonl' | 'unsupported';
  delimiter: string;
  has_header: boolean;
  missing_values: string[];
  fields: ConfigurationField[];
  timestamp_field: string | null;
  timestamp_format: 'iso8601' | 'unix' | 'labview' | 'none';
  timestamp_unit: 's' | 'ms' | 'us' | 'ns' | null;
  timestamp_basis: string;
  timestamp_utc_offset_seconds?: number | null;
  manufacturer?: string | null;
  model?: string | null;
  serial_number?: string | null;
  role?: string;
  sample_count: number;
  warnings: string[];
}
export interface ConfigurationProbe {
  streams: ConfigurationStream[];
  warnings: string[];
  suggested_filename: string;
  suggested_deployment_name?: string;
  suggested_platform_name?: string;
}
export interface ConfigurationDraft {
  deployment_name: string;
  platform_name: string;
  filename: string;
  streams: ConfigurationStream[];
}
export interface ConfigurationPreview {
  toml: string;
  validation: Validation;
  warnings: string[];
  mappings: SourceMapping[];
  digest: string;
}
