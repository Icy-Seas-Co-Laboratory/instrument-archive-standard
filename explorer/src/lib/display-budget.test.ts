import { describe, it, expect } from 'vitest';
import { displayBudget } from './display-budget';
describe('adaptive plot budget', () => {
  it('scales with viewport width while keeping mobile and large screens bounded', () => {
    expect(displayBudget(390)).toBe(1000);
    expect(displayBudget(1200)).toBe(1800);
    expect(displayBudget(10000)).toBe(3000);
    expect(displayBudget(NaN)).toBe(1200);
    expect(displayBudget(1200, 75)).toBe(160);
  });
});
