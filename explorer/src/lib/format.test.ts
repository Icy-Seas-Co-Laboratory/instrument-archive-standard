import { describe, it, expect } from 'vitest';
import { utc } from './format';
describe('exact timestamp presentation', () => {
  it('preserves nanoseconds after the JavaScript safe integer range', () =>
    expect(utc('1767312000000000001')).toBe('2026-01-02T00:00:00.000000001Z'));
  it('handles negative epochs with floor division', () =>
    expect(utc('-1')).toBe('1969-12-31T23:59:59.999999999Z'));
  it('labels missing timestamps explicitly', () => expect(utc(null)).toBe('Unknown'));
});
