/** A display budget follows available pixels, independently of selection size. */
export function displayBudget(width: number, channels = 1): number {
  const usable = Number.isFinite(width) ? width : 800;
  const pixels = Math.max(1000, Math.min(3000, Math.round(usable * 1.5)));
  return Math.min(pixels, Math.max(12, Math.floor(12000 / Math.max(1, channels))));
}
