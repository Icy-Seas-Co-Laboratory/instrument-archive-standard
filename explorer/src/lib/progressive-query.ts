import type { ChannelSeries, QueryRequest, QueryResponse } from './types';

export interface QueryProgress {
  query: QueryRequest | null;
  channels: string[];
  series: ChannelSeries[];
  pending: string[];
  errors: Record<string, string>;
}
type Entry = {
  controller: AbortController;
  status: 'queued' | 'loading' | 'ready' | 'error';
  series?: ChannelSeries;
  error?: string;
};

/** Fetch channels independently so completed scientific results can render immediately. */
export class ProgressiveQuery {
  private query: QueryRequest | null = null;
  private channels: string[] = [];
  private entries = new Map<string, Entry>();
  private active = 0;
  private disposed = false;

  constructor(
    private fetchChannel: (query: QueryRequest, signal: AbortSignal) => Promise<QueryResponse>,
    private changed: (progress: QueryProgress) => void,
    private concurrency = 2
  ) {}

  run(query: QueryRequest) {
    for (const entry of this.entries.values()) entry.controller.abort();
    this.entries.clear();
    this.query = { ...query, channels: [] };
    this.select(query.channels);
  }

  select(channels: string[]) {
    if (this.disposed || !this.query) return;
    this.channels = [...new Set(channels)];
    for (const [key, entry] of this.entries) {
      if (!this.channels.includes(key)) {
        entry.controller.abort();
        this.entries.delete(key);
      }
    }
    for (const key of this.channels) {
      if (!this.entries.has(key)) {
        this.entries.set(key, { controller: new AbortController(), status: 'queued' });
      }
    }
    this.emit();
    this.pump();
  }

  retry(key: string) {
    const entry = this.entries.get(key);
    if (entry?.status !== 'error') return;
    entry.status = 'queued';
    delete entry.error;
    this.emit();
    this.pump();
  }

  dispose() {
    this.disposed = true;
    for (const entry of this.entries.values()) entry.controller.abort();
  }

  private emit() {
    if (this.disposed) return;
    this.changed({
      query: this.query ? { ...this.query, channels: [...this.channels] } : null,
      channels: [...this.channels],
      series: this.channels.flatMap((key) => this.entries.get(key)?.series ?? []),
      pending: this.channels.filter((key) =>
        ['queued', 'loading'].includes(this.entries.get(key)!.status)
      ),
      errors: Object.fromEntries(
        this.channels.flatMap((key) => {
          const entry = this.entries.get(key)!;
          return entry.status === 'error' ? [[key, entry.error!]] : [];
        })
      )
    });
  }

  private pump() {
    if (this.disposed || !this.query) return;
    while (this.active < this.concurrency) {
      const key = this.channels.find((key) => this.entries.get(key)?.status === 'queued');
      if (!key) break;
      const entry = this.entries.get(key)!;
      const query = { ...this.query, channels: [key] };
      entry.status = 'loading';
      this.active++;
      void Promise.resolve()
        .then(() => {
          if (entry.controller.signal.aborted) throw new DOMException('Cancelled', 'AbortError');
          return this.fetchChannel(query, entry.controller.signal);
        })
        .then((response) => {
          if (this.entries.get(key) !== entry || entry.controller.signal.aborted) return;
          const series = response.series.find((series) => series.channel === key);
          if (!series) throw new Error('The TAS response did not include this channel.');
          entry.series = series;
          entry.status = 'ready';
        })
        .catch((error) => {
          if (this.entries.get(key) !== entry || entry.controller.signal.aborted) return;
          entry.status = 'error';
          entry.error = error instanceof Error ? error.message : String(error);
        })
        .finally(() => {
          this.active--;
          this.emit();
          this.pump();
        });
    }
  }
}
