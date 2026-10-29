import type { Nanoseconds, QCFlag } from './types';
export const quality: Record<QCFlag, string> = {
  1: 'Pass',
  2: 'Not evaluated',
  3: 'Suspect',
  4: 'Fail',
  9: 'Missing'
};
export function utc(ns: Nanoseconds | null | undefined): string {
  if (ns == null) return 'Unknown';
  const n = BigInt(ns);
  const sec = n / 1000000000n;
  const remainder = n % 1000000000n;
  const floor = remainder < 0n ? sec - 1n : sec;
  const fraction = remainder < 0n ? remainder + 1000000000n : remainder;
  return (
    new Date(Number(floor) * 1000).toISOString().slice(0, 19) +
    '.' +
    String(fraction).padStart(9, '0') +
    'Z'
  );
}
export function bytes(n: number): string {
  return n < 1024
    ? `${n} B`
    : n < 1048576
      ? `${(n / 1024).toFixed(1)} KiB`
      : `${(n / 1048576).toFixed(1)} MiB`;
}
export function shown(value: unknown): string {
  if (value == null) return 'Unavailable';
  return typeof value === 'number'
    ? Number.isInteger(value)
      ? String(value)
      : value.toPrecision(7)
    : typeof value === 'string'
      ? value
      : JSON.stringify(value);
}
export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
