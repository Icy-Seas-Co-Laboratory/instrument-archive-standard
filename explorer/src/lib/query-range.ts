import type { Coverage } from './types';

/** Keep automatic previews bounded; full coverage is always an explicit option. */
export function initialRange(
  coverage: (Coverage | undefined)[]
): { start: string; end: string } | null {
  const known = coverage.filter(
    (c): c is Coverage & { start_ns: string; end_ns: string } =>
      c?.start_ns != null && c?.end_ns != null
  );
  if (!known.length) return null;
  const start = known.map((c) => BigInt(c.start_ns)).reduce((a, b) => (a < b ? a : b));
  const end = known.map((c) => BigInt(c.end_ns)).reduce((a, b) => (a > b ? a : b));
  if (end - start <= 300_000_000_000n) return null;
  return { start: start.toString(), end: (start + 60_000_000_000n).toString() };
}
