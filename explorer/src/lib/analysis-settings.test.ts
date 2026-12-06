import { describe, expect, it } from 'vitest';
import {
  channelForm,
  channelSettings,
  copyTemporalSettings,
  newProfile,
  profileWithForms
} from './analysis-settings';
import type { Channel, ChannelAnalysis } from './types';
const numeric = { key: 'ctd.temperature', value_type: 'float64' } as Channel;

describe('analysis controls', () => {
  it('records low-pass parameters for backend processing without transforming values in the client', () => {
    const form = channelForm();
    Object.assign(form, {
      smoothing: 'lowpass',
      constant: 120,
      gap: 300,
      warmup: 600,
      interpolation: 'nearest',
      limit: 20
    });
    const setting = channelSettings(form, numeric);
    expect(setting.smoothing).toEqual({
      method: 'lowpass',
      time_constant_seconds: 120,
      max_gap_seconds: 300,
      warmup_seconds: 600
    });
    expect(setting.interpolation).toEqual({
      method: 'nearest',
      max_distance_seconds: 20,
      allowed_qc_flags: [1, 2]
    });
  });
  it('makes window aggregation explicit and excludes interpolation', () => {
    const form = channelForm();
    Object.assign(form, {
      evaluation: 'aggregation',
      aggregation: 'median',
      aggregationWindow: 3600,
      aggregationMinimum: 5,
      interpolation: 'linear'
    });
    const setting = channelSettings(form, numeric);
    expect(setting.aggregation).toEqual({
      method: 'median',
      window_seconds: 3600,
      alignment: 'centered',
      min_samples: 5
    });
    expect(setting.interpolation).toBeNull();
  });
  it('requires units for conversions and an explicit positive linear gap limit', () => {
    const form = channelForm();
    form.scale = 1000;
    expect(() => channelSettings(form, numeric)).toThrow('output units');
    form.units = 'mV';
    form.interpolation = 'linear';
    form.limit = 0;
    expect(() => channelSettings(form, numeric)).toThrow('Interpolation limit');
    form.limit = 30;
    expect(channelSettings(form, numeric)).toMatchObject({
      output_units: 'mV',
      scale: 1000,
      interpolation: { max_gap_seconds: 30 }
    });
  });
  it('rejects empty eligibility, nonnumeric smoothing, and malformed input flags', () => {
    const form = channelForm();
    form.acceptPass = false;
    form.acceptUnknown = false;
    expect(() => channelSettings(form, numeric)).toThrow('eligible input');
    form.acceptPass = true;
    form.smoothing = 'mean';
    expect(() => channelSettings(form, { ...numeric, value_type: 'text' })).toThrow(
      'scalar numeric'
    );
    expect(() => channelForm({ input_qc_flags: 1 as never })).toThrow('list');
  });
  it('copies temporal controls while preserving each channel’s identity, units, conversions, and flags', () => {
    const source = channelForm();
    source.smoothing = 'median';
    source.window = 45;
    source.interpolation = 'nearest';
    source.limit = 5;
    const target = channelForm();
    target.displayName = 'Pressure';
    target.units = 'Pa';
    target.scale = 100000;
    target.range = true;
    target.lower = -1;
    const copied = copyTemporalSettings(source, target);
    expect(copied).toMatchObject({
      smoothing: 'median',
      window: 45,
      interpolation: 'nearest',
      limit: 5,
      displayName: 'Pressure',
      units: 'Pa',
      scale: 100000,
      range: true,
      lower: -1
    });
    expect(target.smoothing).toBe('none');
  });
  it('preserves imported suspect thresholds and flatline severity while editing labels', () => {
    const original: ChannelAnalysis = {
      display_name: 'Old',
      flags: {
        status: 'configured',
        gross_range: { fail: [0, 40], suspect: [2, 38] },
        flatline: { window: 6, tolerance: 0.01, flag: 3 }
      }
    };
    const form = channelForm(original);
    form.displayName = 'Sea temperature';
    const profile = { ...newProfile(), channels: { [numeric.key]: original } };
    const result = profileWithForms(profile, { [numeric.key]: form }, [numeric]);
    expect(result.channels[numeric.key].flags?.gross_range?.suspect).toEqual([2, 38]);
    expect(result.channels[numeric.key].flags?.flatline?.flag).toBe(3);
    expect(profile.channels[numeric.key].display_name).toBe('Old');
  });
});
