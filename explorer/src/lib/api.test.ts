import { afterEach, describe, it, expect, vi } from 'vitest';
import { api, request, ApiError } from './api';
afterEach(() => vi.unstubAllGlobals());
describe('typed API adapter', () => {
  it('retains decimal string timestamps without numeric parsing', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(new Response(JSON.stringify({ timestamp_ns: '1767312000000000001' })))
    );
    expect(await request('test')).toEqual({ timestamp_ns: '1767312000000000001' });
  });
  it('centralizes unavailable and validation diagnostics', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
    await expect(request('archives')).rejects.toThrow('unavailable');
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(
          new Response(JSON.stringify({ detail: 'Invalid interval' }), { status: 422 })
        )
    );
    await expect(request('archives')).rejects.toEqual(new ApiError('Invalid interval', 422));
  });
  it('preserves request cancellation instead of reporting a service outage', async () => {
    const controller = new AbortController();
    controller.abort();
    const reason = new DOMException('Cancelled', 'AbortError');
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(reason));
    await expect(api.metadata('archive', controller.signal)).rejects.toBe(reason);
  });
  it('cancels a pending API worker explicitly without reusing the aborted signal', async () => {
    const controller = new AbortController();
    const fetcher = vi.fn().mockImplementation((url: string, init: RequestInit) => {
      if (url.endsWith('/cancel')) return Promise.resolve(new Response('{}'));
      return new Promise((_resolve, reject) =>
        init.signal!.addEventListener('abort', () => reject(init.signal!.reason))
      );
    });
    vi.stubGlobal('fetch', fetcher);
    const pending = api.query('archive', { channels: ['a'], mode: 'native' }, controller.signal);
    const rejected = expect(pending).rejects.toBeDefined();
    controller.abort();
    await rejected;
    expect(fetcher).toHaveBeenCalledTimes(2);
    const queryBody = JSON.parse(fetcher.mock.calls[0][1].body);
    const [cancelUrl, cancelInit] = fetcher.mock.calls[1];
    expect(cancelUrl).toBe('/api/tas/archives/archive/query/cancel');
    expect(JSON.parse(cancelInit.body)).toEqual({ query_id: queryBody.query_id });
    expect(cancelInit.signal).toBeUndefined();
    expect(cancelInit.keepalive).toBe(true);
  });
  it('removes the cancellation listener after a query completes', async () => {
    const controller = new AbortController();
    const fetcher = vi.fn().mockResolvedValue(new Response('{}'));
    vi.stubGlobal('fetch', fetcher);
    await api.query('archive', { channels: ['a'], mode: 'native' }, controller.signal);
    controller.abort();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it('builds a full-resolution streamed export URL independent of plot limits', () => {
    const url = api.exportUrl('a', {
      channels: ['ctd.01.temperature', 'ctd.01.pressure'],
      mode: 'native',
      start: '2026-01-02T00:00:00.000000001Z',
      max_points: 12
    });
    const params = new URL(url, 'http://localhost').searchParams;
    expect(params.getAll('channels')).toHaveLength(2);
    expect(params.has('max_points')).toBe(false);
    expect(params.get('start')).toContain('000000001Z');
  });
});
