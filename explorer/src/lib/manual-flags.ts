import type { ManualFlagInput, ManualFlagRecord } from './types';

/** Exact form validation only. Scientific processing remains in TAS. */
export function timestampNs(value: string): bigint {
  const text = value.trim();
  let ns: bigint;
  if (/^-?\d+$/.test(text)) ns = BigInt(text);
  else {
    const match = /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)$/.exec(text);
    if (!match)
      throw new Error('Use an ISO timestamp with an explicit UTC offset, or decimal nanoseconds.');
    const milliseconds = Date.parse(`${match[1]}${match[3]}`);
    if (!Number.isFinite(milliseconds)) throw new Error('Timestamp is not a valid calendar date.');
    // Date.parse normalizes dates such as February 30; reject those rather than silently changing a flag.
    const calendar = Date.parse(`${match[1]}Z`);
    if (new Date(calendar).toISOString().slice(0, 19) !== match[1])
      throw new Error('Timestamp is not a valid calendar date.');
    ns = BigInt(milliseconds) * 1000000n + BigInt((match[2] ?? '').padEnd(9, '0') || '0');
  }
  if (ns < -9223372036854775808n || ns > 9223372036854775807n)
    throw new Error('Timestamp is outside the archive nanosecond range.');
  return ns;
}
export function flagInput(input: ManualFlagInput): ManualFlagInput {
  const start = timestampNs(input.start),
    end = timestampNs(input.end);
  if (end <= start) throw new Error('End must be later than start; the end is exclusive.');
  if (!input.channels.length) throw new Error('Select at least one target channel.');
  if (input.flag !== 3 && input.flag !== 4) throw new Error('Choose suspect or fail severity.');
  if (!input.reason.trim()) throw new Error('A scientific reason is required.');
  return {
    ...input,
    start: input.start.trim(),
    end: input.end.trim(),
    channels: [...new Set(input.channels)],
    reason: input.reason.trim(),
    reviewer: input.reviewer?.trim() || null
  };
}
export function overlaps(
  flag: Pick<ManualFlagRecord, 'start_ns' | 'end_ns'>,
  start?: string,
  end?: string
): boolean {
  try {
    return (
      (!start || BigInt(flag.end_ns) > timestampNs(start)) &&
      (!end || BigInt(flag.start_ns) < timestampNs(end))
    );
  } catch {
    return false;
  }
}
export function hiddenTargets(targets: string[], displayed: string[]): number {
  return targets.filter((key) => !displayed.includes(key)).length;
}
/** Restrict drag positions before rounding relative offsets, never round epoch nanoseconds. */
export function selectedRange(
  origin: bigint,
  left: number,
  right: number,
  minimum: number,
  maximum: number
): [string, string] | null {
  if (![left, right, minimum, maximum].every(Number.isFinite)) return null;
  const a = origin + BigInt(Math.round(Math.max(minimum, Math.min(left, right)) * 1e9));
  const b = origin + BigInt(Math.round(Math.min(maximum, Math.max(left, right)) * 1e9));
  return b > a ? [a.toString(), b.toString()] : null;
}
