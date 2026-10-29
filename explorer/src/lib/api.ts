import type {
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
  SourceMapping
} from './types';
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
    response = await fetch(`/api/tas/${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...init.headers }
    });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError(
      'The TAS service is unavailable. Check the API process and TAS_API_URL.',
      503
    );
  }
  if (!response.ok) {
    let message = `TAS request failed (${response.status})`;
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
export const api = {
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
  metadata: (id: string, signal?: AbortSignal) =>
    request<Metadata>(`archives/${encodeURIComponent(id)}/metadata`, { signal }),
  query: async (id: string, query: QueryRequest, signal?: AbortSignal) => {
    if (signal?.aborted) throw signal.reason;
    const path = `archives/${encodeURIComponent(id)}/query`;
    const query_id = crypto.randomUUID();
    // A completed POST body can outlive its browser connection in Node's proxy.
    // Explicit cancellation also stops the API worker in that case.
    const cancel = () => {
      void fetch(`/api/tas/${path}/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query_id }),
        keepalive: true
      }).catch(() => {
        /* Cancellation is best effort if the service is offline. */
      });
    };
    signal?.addEventListener('abort', cancel, { once: true });
    try {
      return await request<QueryResponse>(path, {
        method: 'POST',
        body: JSON.stringify({ ...query, query_id }),
        signal
      });
    } finally {
      signal?.removeEventListener('abort', cancel);
    }
  },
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
        params.set(key, String(value));
    return `/api/tas/archives/${encodeURIComponent(id)}/export.csv?${params}`;
  }
};
