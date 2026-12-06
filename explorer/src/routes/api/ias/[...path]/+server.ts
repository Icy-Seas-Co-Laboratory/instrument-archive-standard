import { env } from '$env/dynamic/private';
import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
const proxy: RequestHandler = async ({ params, url, request, fetch }) => {
  const path = params.path ?? '';
  if (
    !/^(archives|candidates|jobs|configurations|publishers|workspace)(\/[^?#]*)?$/.test(path) ||
    path.split('/').some((p) => p === '..' || p === '.' || p.includes('%'))
  )
    return json({ detail: 'Invalid IAS route' }, { status: 400 });
  const base = (env.IAS_API_URL || env.TAS_API_URL || 'http://127.0.0.1:8008').replace(/\/$/, '');
  try {
    const body = ['POST', 'PATCH'].includes(request.method) ? await request.text() : undefined;
    const bodyLimit = path.startsWith('configurations') || path === 'jobs' ? 1048576 : 65536;
    if (body && new TextEncoder().encode(body).byteLength > bodyLimit)
      return json({ detail: `Request exceeds ${bodyLimit / 1024} KiB` }, { status: 413 });
    const upstream = await fetch(`${base}/explorer/${path}${url.search}`, {
      method: request.method,
      body,
      headers: body ? { 'content-type': 'application/json' } : undefined,
      signal: request.signal
    });
    const headers = new Headers({ 'cache-control': 'no-store' });
    for (const name of ['content-type', 'content-disposition', 'content-length']) {
      const value = upstream.headers.get(name);
      if (value) headers.set(name, value);
    }
    return new Response(upstream.body, { status: upstream.status, headers });
  } catch {
    return json(
      { detail: 'IAS Explorer is unavailable. Reopen IAS Explorer with the launcher, then retry.' },
      { status: 503 }
    );
  }
};
export const GET = proxy;
export const POST = proxy;
export const PATCH = proxy;
