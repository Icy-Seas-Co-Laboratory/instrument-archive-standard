/** Human-readable navigation labels; scientific keys are never changed. */
export function logTypeLabel(key: string): string {
  const words = key
    .replace(/_publisher$/i, '')
    .split(/[._-]+/)
    .filter(Boolean);
  return words
    .map((word) =>
      /^(adc|ctd|gps|par|ad\d+|acs|nmea)$/i.test(word)
        ? word.toUpperCase()
        : word.charAt(0).toUpperCase() + word.slice(1)
    )
    .join(' ');
}
