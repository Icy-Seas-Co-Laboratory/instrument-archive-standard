import type {
  ManualFlagSnapshot,
  ManualFlagInput,
  ManualFlagRecord,
  ManualFlagHistory,
  ArchiveSummary,
  Candidates,
  ImportJob,
  Metadata,
  QueryRequest,
  QueryResponse,
  RecordPreview,
  Candidate,
  ConfigurationDraft,
  ConfigurationPreview,
  ConfigurationProbe,
  SourceMapping,
  PublisherPreflight,
  Workspace,
  PlotJob,
  ObservationPage,
  ExportJob,
  AnalysisProfile,
  AnalysisProfileRevision,
  TransformationFormula
} from './types';
import { chooseDesktopFolder, isDesktop } from './desktop';
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number
  ) {
    super(message);
    this.name = 'ApiError';
  }
}
export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/ias/${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...init.headers }
    });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError(
      'IAS Explorer is unavailable. Reopen IAS Explorer with the launcher, then retry.',
      503
    );
  }
  if (!response.ok) {
    let message = `IAS request failed (${response.status})`;
    try {
      const body = await response.json();
      message = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* keep HTTP status */
    }
    throw new ApiError(message, response.status);
  }
  return response.json() as Promise<T>;
}
export function waitForPoll(signal?: AbortSignal, milliseconds = 200): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(signal.reason);
    const cancel = () => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', cancel);
      resolve();
    }, milliseconds);
    signal?.addEventListener('abort', cancel, { once: true });
  });
}
export const api = {
  manualFlags: (id: string, signal?: AbortSignal) =>
    request<ManualFlagSnapshot>(`archives/${encodeURIComponent(id)}/manual-flags`, { signal }),
  saveManualFlag: (id: string, body: ManualFlagInput, flagId?: string) =>
    request<ManualFlagSnapshot & { flag: ManualFlagRecord }>(
      `archives/${encodeURIComponent(id)}/manual-flags${flagId ? `/${encodeURIComponent(flagId)}` : ''}`,
      { method: flagId ? 'PATCH' : 'POST', body: JSON.stringify(body) }
    ),
  retractManualFlag: (
    id: string,
    flagId: string,
    body: {
      expected_revision: string;
      reason: string;
      reviewer?: string | null;
    }
  ) =>
    request<ManualFlagSnapshot & { flag: ManualFlagRecord }>(
      `archives/${encodeURIComponent(id)}/manual-flags/${encodeURIComponent(flagId)}/retract`,
      { method: 'POST', body: JSON.stringify(body) }
    ),
  manualFlagHistory: (id: string, flagId: string) =>
    request<{ id: string; history: ManualFlagHistory[] }>(
      `archives/${encodeURIComponent(id)}/manual-flags/${encodeURIComponent(flagId)}/history`
    ),
  transformations: (id: string, signal?: AbortSignal) =>
    request<{ formulas: TransformationFormula[] }>(
      `archives/${encodeURIComponent(id)}/transformations`,
      { signal }
    ),
  validateTransformations: (id: string, profile: AnalysisProfile, signal?: AbortSignal) =>
    request<{ valid: boolean }>(`archives/${encodeURIComponent(id)}/transformations/validate`, {
      method: 'POST',
      body: JSON.stringify(profile),
      signal
    }),
  analysisProfiles: (id: string, signal?: AbortSignal) =>
    request<{ profiles: AnalysisProfileRevision[] }>(
      `archives/${encodeURIComponent(id)}/analysis-profiles`,
      { signal }
    ),
  saveAnalysisProfile: (
    id: string,
    profile: AnalysisProfile,
    profile_id?: string,
    expected_revision?: string
  ) =>
    request<AnalysisProfileRevision>(`archives/${encodeURIComponent(id)}/analysis-profiles`, {
      method: 'POST',
      body: JSON.stringify({ profile, ...(profile_id ? { profile_id, expected_revision } : {}) })
    }),
  workspace: () => request<Workspace>('workspace'),
  createDemo: () => request<ArchiveSummary>('workspace/demo', { method: 'POST' }),
  chooseWorkspaceFolder: (kind: 'archives' | 'imports') =>
    isDesktop()
      ? chooseDesktopFolder(kind)
      : request<Workspace>('workspace/choose-folder', {
          method: 'POST',
          body: JSON.stringify({ kind })
        }),
  publisherPreflight: (path: string, time_reference: 'unresolved' | 'labview-system') =>
    request<PublisherPreflight>('publishers/preflight', {
      method: 'POST',
      body: JSON.stringify({ path, time_reference })
    }),
  importPublishers: (name: string, preflight_id: string) =>
    request<ImportJob>('publishers/jobs', {
      method: 'POST',
      body: JSON.stringify({ name, preflight_id })
    }),
  probeConfiguration: (sources: string[], signal?: AbortSignal) =>
    request<ConfigurationProbe>('configurations/probe', {
      method: 'POST',
      body: JSON.stringify({ sources }),
      signal
    }),
  previewConfiguration: (draft: ConfigurationDraft, signal?: AbortSignal) =>
    request<ConfigurationPreview>('configurations/preview', {
      method: 'POST',
      body: JSON.stringify(draft),
      signal
    }),
  saveConfiguration: (body: {
    filename: string;
    toml: string;
    digest: string;
    sources: SourceMapping[];
  }) => request<Candidate>('configurations', { method: 'POST', body: JSON.stringify(body) }),
  archives: () => request<ArchiveSummary[]>('archives'),
  validateArchive: (id: string) =>
    request<ArchiveSummary>(`archives/${encodeURIComponent(id)}/validate`, { method: 'POST' }),
  candidates: () => request<Candidates>('candidates'),
  register: (path: string) =>
    request<ArchiveSummary>('archives', { method: 'POST', body: JSON.stringify({ path }) }),
  metadata: (id: string, signal?: AbortSignal, detail: 'full' | 'overview' = 'full') =>
    request<Metadata>(
      `archives/${encodeURIComponent(id)}/metadata${detail === 'overview' ? '?detail=overview' : ''}`,
      { signal }
    ),
  query: async (
    id: string,
    query: QueryRequest,
    signal?: AbortSignal,
    onprogress?: (progress: PlotJob) => void
  ): Promise<QueryResponse> => {
    if (signal?.aborted) throw signal.reason;
    const path = `archives/${encodeURIComponent(id)}/query`;
    const query_id = crypto.randomUUID();
    let job_id: string | undefined;
    // A completed POST body can outlive its browser connection in Node's proxy.
    // Explicit cancellation also stops the API worker in that case.
    const cancel = () => {
      void fetch(
        `/api/ias/${job_id ? `${path}/jobs/${encodeURIComponent(job_id)}/cancel` : `${path}/cancel`}`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(job_id ? {} : { query_id }),
          keepalive: true
        }
      ).catch(() => {
        /* Cancellation is best effort if the service is offline. */
      });
    };
    signal?.addEventListener('abort', cancel, { once: true });
    try {
      const started = await request<PlotJob>(`${path}/start`, {
        method: 'POST',
        body: JSON.stringify({ ...query, query_id }),
        signal
      });
      job_id = started.job_id;
      if (signal?.aborted) {
        cancel();
        throw signal.reason;
      }
      let job = started;
      while (true) {
        onprogress?.(job);
        if (job.status === 'completed' && job.result) return job.result;
        if (job.status === 'failed')
          throw new ApiError(
            job.error ?? 'This channel could not be prepared. Retry the query.',
            422
          );
        if (job.status === 'cancelled') throw new DOMException('Query cancelled', 'AbortError');
        await waitForPoll(signal);
        job = await request<PlotJob>(`${path}/jobs/${encodeURIComponent(job_id)}`, { signal });
      }
    } finally {
      signal?.removeEventListener('abort', cancel);
    }
  },
  observationPage: async (
    id: string,
    query: QueryRequest,
    page_size: number,
    cursor: string | undefined,
    qc_filter: string,
    signal?: AbortSignal
  ) => {
    if (signal?.aborted) throw signal.reason;
    const query_id = crypto.randomUUID();
    const cancel = () => {
      void fetch(`/api/ias/archives/${encodeURIComponent(id)}/query/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query_id }),
        keepalive: true
      }).catch(() => {});
    };
    signal?.addEventListener('abort', cancel, { once: true });
    try {
      return await request<ObservationPage>(`archives/${encodeURIComponent(id)}/observations`, {
        method: 'POST',
        body: JSON.stringify({ ...query, page_size, cursor, qc_filter, query_id }),
        signal
      });
    } finally {
      signal?.removeEventListener('abort', cancel);
    }
  },
  startExport: (id: string, query: QueryRequest, signal?: AbortSignal) =>
    request<ExportJob>(`archives/${encodeURIComponent(id)}/exports`, {
      method: 'POST',
      body: JSON.stringify(query),
      signal
    }),
  exportStatus: (id: string, job: string, signal?: AbortSignal) =>
    request<ExportJob>(`archives/${encodeURIComponent(id)}/exports/${encodeURIComponent(job)}`, {
      signal
    }),
  cancelExport: (id: string, job: string) =>
    request<ExportJob>(
      `archives/${encodeURIComponent(id)}/exports/${encodeURIComponent(job)}/cancel`,
      { method: 'POST', body: '{}' }
    ),
  exportDownloadUrl: (id: string, job: string) =>
    `/api/ias/archives/${encodeURIComponent(id)}/exports/${encodeURIComponent(job)}/download`,
  jobs: () => request<ImportJob[]>('jobs'),
  import: (body: { name: string; config: string; sources: SourceMapping[] }) =>
    request<ImportJob>('jobs', { method: 'POST', body: JSON.stringify(body) }),
  record: (id: string, stream: string, segment: string, record: number) =>
    request<RecordPreview>(
      `archives/${encodeURIComponent(id)}/record?${new URLSearchParams({ stream, segment_uuid: segment, record_id: String(record) })}`
    ),
  exportUrl: (id: string, query: QueryRequest) => {
    const params = new URLSearchParams();
    for (const channel of query.channels) params.append('channels', channel);
    for (const [key, value] of Object.entries(query))
      if (key !== 'channels' && key !== 'max_points' && value !== undefined)
        params.set(key, key === 'analysis' ? JSON.stringify(value) : String(value));
    return `/api/ias/archives/${encodeURIComponent(id)}/export.csv?${params}`;
  }
};
