import { describe, expect, it, vi } from 'vitest';
import { ProgressiveQuery, type QueryProgress } from './progressive-query';
import type { QueryRequest, QueryResponse } from './types';

const range: QueryRequest = { channels: ['a', 'b', 'c'], mode: 'native', start: '1', end: '10' };
function harness() {
  const calls: {
    query: QueryRequest;
    signal: AbortSignal;
    resolve: (result: QueryResponse) => void;
    reject: (error: Error) => void;
  }[] = [];
  let state: QueryProgress = { query: null, channels: [], series: [], pending: [], errors: {} };
  const changed = vi.fn((next: QueryProgress) => {
    state = next;
  });
  const queue = new ProgressiveQuery(
    (query, signal) =>
      new Promise((resolve, reject) => {
        calls.push({ query, signal, resolve, reject });
      }),
    changed
  );
  return {
    queue,
    calls,
    changed,
    get state() {
      return state;
    }
  };
}
function answer(channel: string, mode: QueryResponse['mode'] = 'native'): QueryResponse {
  return {
    mode,
    max_points: 1200,
    series: [
      {
        channel,
        rows: [],
        units: null,
        total_points: 0,
        returned_points: 0,
        downsampled: false,
        omitted_anomalies: 0
      }
    ]
  };
}
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe('progressive channel queries', () => {
  it('limits concurrency and publishes each channel as it finishes, preserving selection order', async () => {
    const h = harness();
    h.queue.run(range);
    await flush();
    expect(h.calls.map((c) => c.query.channels)).toEqual([['a'], ['b']]);
    h.calls[1].resolve(answer('b'));
    await flush();
    expect(h.state.series.map((s) => s.channel)).toEqual(['b']);
    expect(h.calls).toHaveLength(3);
    h.calls[2].resolve(answer('c'));
    h.calls[0].resolve(answer('a'));
    await flush();
    expect(h.state.series.map((s) => s.channel)).toEqual(['a', 'b', 'c']);
    expect(h.state.pending).toEqual([]);
  });
  it('adds only the new channel and removes plots immediately without cancelling other work', async () => {
    const h = harness();
    h.queue.run({ ...range, channels: ['a', 'b'] });
    await flush();
    h.calls[0].resolve(answer('a'));
    await flush();
    h.queue.select(['a', 'b', 'c']);
    await flush();
    expect(h.calls).toHaveLength(3);
    expect(h.calls[1].signal.aborted).toBe(false);
    h.queue.select(['b', 'c']);
    expect(h.state.series).toEqual([]);
    expect(h.calls[1].signal.aborted).toBe(false);
    h.calls[1].resolve(answer('b'));
    h.calls[2].resolve(answer('c'));
    await flush();
    expect(h.state.series.map((s) => s.channel)).toEqual(['b', 'c']);
  });
  it('ignores stale responses after replacing a range and aborts removed channels', async () => {
    const h = harness();
    h.queue.run({ ...range, channels: ['a', 'b'] });
    await flush();
    h.queue.run({ ...range, channels: ['a'], start: '2' });
    expect(h.calls.every((c) => c.signal.aborted)).toBe(true);
    h.calls[0].resolve(answer('a'));
    h.calls[1].resolve(answer('b'));
    await flush();
    expect(h.state.series).toEqual([]);
    expect(h.calls[2].query.start).toBe('2');
    h.queue.select([]);
    expect(h.calls[2].signal.aborted).toBe(true);
    h.calls[2].resolve(answer('a'));
    await flush();
    expect(h.state.series).toEqual([]);
  });
  it('isolates errors and retries only the failed channel', async () => {
    const h = harness();
    h.queue.run({ ...range, channels: ['a', 'b'] });
    await flush();
    h.calls[0].resolve(answer('a'));
    h.calls[1].reject(new Error('Slow instrument'));
    await flush();
    expect(h.state.series.map((s) => s.channel)).toEqual(['a']);
    expect(h.state.errors).toEqual({ b: 'Slow instrument' });
    h.queue.retry('b');
    await flush();
    expect(h.calls[2].query.channels).toEqual(['b']);
    h.calls[2].resolve(answer('b'));
    await flush();
    expect(h.state.errors).toEqual({});
    expect(h.state.series).toHaveLength(2);
  });
  it('stops notifications and queued work after navigation', async () => {
    const h = harness();
    h.queue.run(range);
    await flush();
    h.queue.dispose();
    const count = h.changed.mock.calls.length;
    expect(h.calls.every((c) => c.signal.aborted)).toBe(true);
    h.calls[0].resolve(answer('a'));
    h.calls[1].resolve(answer('b'));
    await flush();
    expect(h.changed).toHaveBeenCalledTimes(count);
    expect(h.calls).toHaveLength(2);
  });
  it('keeps previous plots visible while a replacement is running or cancelled', async () => {
    const h = harness();
    h.queue.run({ ...range, channels: ['a'] });
    await flush();
    h.calls[0].resolve(answer('a'));
    await flush();
    h.queue.run({ ...range, channels: ['a'], start: '2' });
    await flush();
    expect(h.state.series.map((s) => s.channel)).toEqual(['a']);
    expect(h.state.stale).toEqual(['a']);
    h.queue.cancel();
    expect(h.state.pending).toEqual([]);
    expect(h.state.cancelled).toBe(true);
    expect(h.state.series.map((s) => s.channel)).toEqual(['a']);
    expect(h.calls[1].signal.aborted).toBe(true);
  });
  it('bounds retained rows across many channels without fetching completed channels again', async () => {
    const channels = Array.from({ length: 75 }, (_, i) => `sensor.${i}`);
    const fetcher = vi.fn(async (query: QueryRequest) => {
      const response = answer(query.channels[0]);
      response.series[0].rows = Array.from({ length: 3000 }, (_, i) => ({
        timestamp_ns: String(i),
        value: i,
        units: null,
        qc: 2
      }));
      response.series[0].total_points = 3000;
      response.series[0].returned_points = 3000;
      return response;
    });
    let latest: QueryProgress | undefined;
    const queue = new ProgressiveQuery(fetcher, (state) => {
      latest = state;
      expect(state.series.reduce((sum, series) => sum + series.rows.length, 0)).toBeLessThanOrEqual(
        12000
      );
    });
    queue.run({ ...range, channels });
    await flush();
    expect(latest?.series).toHaveLength(75);
    expect(fetcher).toHaveBeenCalledTimes(75);
    queue.select(channels.slice(0, 2), 1200);
    expect(fetcher).toHaveBeenCalledTimes(75);
    queue.dispose();
  });
});

describe('analysis query identity', () => {
  it('freezes draft settings for queued channels and clears plots from a different profile', async () => {
    const h = harness();
    const profile = {
      schema_version: 1 as const,
      name: 'First',
      description: '',
      channels: { a: { smoothing: { method: 'none' as const } } }
    };
    h.queue.run({ ...range, analysis: profile });
    profile.name = 'Edited after submission';
    await flush();
    expect(h.calls[0].query.analysis?.name).toBe('First');
    h.calls[0].resolve(answer('a'));
    await flush();
    expect(h.calls[2].query.analysis?.name).toBe('First');
    expect(h.state.series).toHaveLength(1);
    h.queue.run({ ...range, analysis: { ...profile, name: 'Second' } });
    expect(h.state.series).toHaveLength(0);
    expect(h.calls[1].signal.aborted).toBe(true);
    h.calls[1].resolve(answer('b'));
    await flush();
    expect(h.state.series).toHaveLength(0);
    h.queue.dispose();
  });
});

it('clears old results and stops pending requests when a profile is selected without running it', async () => {
  const h = harness();
  h.queue.run(range);
  await flush();
  h.calls[0].resolve(answer('a'));
  await flush();
  expect(h.state.series).toHaveLength(1);
  h.queue.clear();
  expect(h.state.query).toBeNull();
  expect(h.state.series).toHaveLength(0);
  expect(h.state.pending).toHaveLength(0);
  expect(h.calls[1].signal.aborted).toBe(true);
  h.calls[1].resolve(answer('b'));
  await flush();
  expect(h.state.series).toHaveLength(0);
  h.queue.dispose();
});
