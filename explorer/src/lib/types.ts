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
  count: number;
  [key: string]: unknown;
}
export interface Metadata {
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
export interface Observation {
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
  native_value?: unknown;
  units: string | null;
  native_units?: string | null;
  qc: QCFlag | null;
  qc_results?: Record<string, unknown>;
  qc_evaluation_state?: string;
  status?: 'observed' | 'interpolated' | 'held' | 'stale' | 'unavailable';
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
  channel: string;
  units: string | null;
  rows: Observation[];
  total_points: number;
  returned_points: number;
  downsampled: boolean;
  omitted_anomalies: number;
  gaps_omitted?: number;
}
export interface QueryResponse {
  mode: QueryMode;
  series: ChannelSeries[];
  max_points: number;
}
export type QueryMode = 'native' | 'at' | 'series' | 'latest';
export interface QueryRequest {
  channels: string[];
  start?: string;
  end?: string;
  mode: QueryMode;
  timestamp?: string;
  step_seconds?: number;
  max_points?: number;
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
