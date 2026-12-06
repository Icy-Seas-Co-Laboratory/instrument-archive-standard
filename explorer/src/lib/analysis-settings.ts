import type { AnalysisProfile, ChannelAnalysis, Channel, QCFlag } from './types';

export interface ChannelForm {
  displayName: string;
  units: string;
  scale: number;
  offset: number;
  acceptPass: boolean;
  acceptUnknown: boolean;
  acceptSuspect: boolean;
  acceptFail: boolean;
  smoothing: 'none' | 'mean' | 'median' | 'lowpass';
  alignment: 'centered' | 'trailing';
  window: number;
  minimum: number;
  gap: number;
  constant: number;
  warmup: number;
  interpolation: 'inherit' | 'none' | 'nearest' | 'previous' | 'linear' | 'circular_linear';
  evaluation: 'interpolation' | 'aggregation';
  aggregation: 'mean' | 'median' | 'min' | 'max';
  aggregationWindow: number;
  aggregationAlignment: 'centered' | 'trailing';
  aggregationMinimum: number;
  limit: number;
  period: number;
  range: boolean;
  lower: number;
  upper: number;
  rate: boolean;
  maximumRate: number;
  flatline: boolean;
  flatlineWindow: number;
  flatlineTolerance: number;
}
export const newProfile = (): AnalysisProfile => ({
  schema_version: 1,
  name: 'My analysis',
  description: '',
  channels: {}
});
export function channelForm(setting: ChannelAnalysis = {}): ChannelForm {
  const flags = setting.input_qc_flags ?? [1, 2];
  if (!Array.isArray(flags) || flags.some((flag) => ![1, 2, 3, 4].includes(flag)))
    throw new Error('Eligible input flags must be a list containing only 1, 2, 3, or 4.');
  return {
    displayName: setting.display_name ?? '',
    units: setting.output_units ?? '',
    scale: setting.scale ?? 1,
    offset: setting.offset ?? 0,
    acceptPass: flags.includes(1),
    acceptUnknown: flags.includes(2),
    acceptSuspect: flags.includes(3),
    acceptFail: flags.includes(4),
    smoothing: setting.smoothing?.method ?? 'none',
    alignment: setting.smoothing?.alignment ?? 'centered',
    window: setting.smoothing?.window_seconds ?? 60,
    minimum: setting.smoothing?.min_samples ?? 1,
    gap: setting.smoothing?.max_gap_seconds ?? 60,
    constant: setting.smoothing?.time_constant_seconds ?? 60,
    warmup:
      setting.smoothing?.warmup_seconds ?? 5 * (setting.smoothing?.time_constant_seconds ?? 60),
    interpolation: setting.interpolation?.method ?? 'inherit',
    limit:
      setting.interpolation?.max_gap_seconds ??
      setting.interpolation?.max_distance_seconds ??
      setting.interpolation?.max_age_seconds ??
      60,
    evaluation: setting.aggregation ? 'aggregation' : 'interpolation',
    aggregation: setting.aggregation?.method ?? 'mean',
    aggregationWindow: setting.aggregation?.window_seconds ?? 3600,
    aggregationAlignment: setting.aggregation?.alignment ?? 'centered',
    aggregationMinimum: setting.aggregation?.min_samples ?? 1,
    period: setting.interpolation?.period ?? 360,
    range: !!setting.flags?.gross_range,
    lower: setting.flags?.gross_range?.fail[0] ?? 0,
    upper: setting.flags?.gross_range?.fail[1] ?? 100,
    rate: !!setting.flags?.rate_of_change,
    maximumRate: setting.flags?.rate_of_change?.fail ?? 1,
    flatline: !!setting.flags?.flatline,
    flatlineWindow: setting.flags?.flatline?.window ?? 5,
    flatlineTolerance: setting.flags?.flatline?.tolerance ?? 0
  };
}
const finite = (n: number, name: string, minimum = -Infinity, exclusive = false) => {
  if (!Number.isFinite(n) || (exclusive ? n <= minimum : n < minimum))
    throw new Error(
      `${name} must be ${exclusive ? 'greater than' : 'at least'} ${minimum === -Infinity ? 'a finite number' : minimum}.`
    );
  return n;
};
export function channelSettings(
  form: ChannelForm,
  channel?: Channel,
  original: ChannelAnalysis = {}
): ChannelAnalysis {
  finite(form.scale, 'Scale');
  finite(form.offset, 'Offset');
  const input_qc_flags = ([1, 2, 3, 4] as QCFlag[]).filter(
    (_, i) => [form.acceptPass, form.acceptUnknown, form.acceptSuspect, form.acceptFail][i]
  );
  if (!input_qc_flags.length) throw new Error('Choose at least one eligible input quality flag.');
  if ((form.scale !== 1 || form.offset !== 0) && !form.units.trim())
    throw new Error('Enter output units for a numeric conversion.');
  const numeric = !channel || /^(?:float|u?int)\d+$/.test(channel.value_type);
  if (!numeric && (form.smoothing !== 'none' || form.scale !== 1 || form.offset !== 0))
    throw new Error('Smoothing and numeric conversion require a scalar numeric channel.');
  if (
    !numeric &&
    (form.evaluation === 'aggregation' ||
      ['linear', 'circular_linear'].includes(form.interpolation))
  )
    throw new Error('Aggregation and linear interpolation require a scalar numeric channel.');
  if (!numeric && (form.range || form.rate || form.flatline))
    throw new Error('Numeric output flags require a scalar numeric channel.');
  const smoothing: NonNullable<ChannelAnalysis['smoothing']> = { method: form.smoothing };
  if (['mean', 'median'].includes(form.smoothing)) {
    smoothing.window_seconds = finite(form.window, 'Window duration', 0, true);
    smoothing.alignment = form.alignment;
    smoothing.min_samples = finite(form.minimum, 'Minimum samples', 1);
    if (!Number.isInteger(form.minimum)) throw new Error('Minimum samples must be a whole number.');
    smoothing.max_gap_seconds = finite(form.gap, 'Maximum source gap', 0, true);
  }
  if (form.smoothing === 'lowpass') {
    smoothing.time_constant_seconds = finite(form.constant, 'Time constant', 0, true);
    smoothing.max_gap_seconds = finite(form.gap, 'Gap reset duration', 0, true);
    smoothing.warmup_seconds = finite(form.warmup, 'Warm-up duration', 0);
  }
  let interpolation: ChannelAnalysis['interpolation'] = null;
  if (form.evaluation === 'interpolation' && form.interpolation !== 'inherit') {
    interpolation = {
      method: form.interpolation,
      allowed_qc_flags: original.interpolation?.allowed_qc_flags ?? input_qc_flags
    };
    if (form.interpolation !== 'none') {
      const limit = finite(
        form.limit,
        'Interpolation limit',
        0,
        ['linear', 'circular_linear'].includes(form.interpolation)
      );
      if (form.interpolation === 'nearest') interpolation.max_distance_seconds = limit;
      else if (form.interpolation === 'previous') interpolation.max_age_seconds = limit;
      else interpolation.max_gap_seconds = limit;
    }
    if (form.interpolation === 'circular_linear')
      interpolation.period = finite(form.period, 'Circular period', 0, true);
  }
  let flags: ChannelAnalysis['flags'] = null;
  if (form.range || form.rate || form.flatline) {
    flags = { status: 'configured' };
    if (form.range) {
      finite(form.lower, 'Lower bound');
      finite(form.upper, 'Upper bound');
      if (form.lower >= form.upper)
        throw new Error('The lower range bound must be below the upper bound.');
      flags.gross_range = { ...original.flags?.gross_range, fail: [form.lower, form.upper] };
    }
    if (form.rate)
      flags.rate_of_change = {
        ...original.flags?.rate_of_change,
        fail: finite(form.maximumRate, 'Maximum absolute rate', 0, true)
      };
    if (form.flatline) {
      finite(form.flatlineWindow, 'Flatline sample count', 2);
      if (!Number.isInteger(form.flatlineWindow))
        throw new Error('Flatline sample count must be a whole number.');
      flags.flatline = {
        window: form.flatlineWindow,
        tolerance: finite(form.flatlineTolerance, 'Flatline tolerance', 0),
        flag: original.flags?.flatline?.flag ?? 4
      };
    }
  }
  let aggregation: ChannelAnalysis['aggregation'] = null;
  if (form.evaluation === 'aggregation') {
    finite(form.aggregationMinimum, 'Minimum aggregation samples', 1);
    if (!Number.isInteger(form.aggregationMinimum))
      throw new Error('Minimum aggregation samples must be a whole number.');
    aggregation = {
      method: form.aggregation,
      window_seconds: finite(form.aggregationWindow, 'Aggregation window', 0, true),
      alignment: form.aggregationAlignment,
      min_samples: form.aggregationMinimum
    };
  }
  return {
    ...original,
    display_name: form.displayName.trim() || null,
    output_units: form.units.trim() || null,
    scale: form.scale,
    offset: form.offset,
    input_qc_flags,
    smoothing,
    interpolation,
    aggregation,
    flags
  };
}
/** Copy controls only; every numerical processing stage remains on the backend. */
export function copyTemporalSettings(source: ChannelForm, target: ChannelForm): ChannelForm {
  const fields = [
    'acceptPass',
    'acceptUnknown',
    'acceptSuspect',
    'acceptFail',
    'smoothing',
    'alignment',
    'window',
    'minimum',
    'gap',
    'constant',
    'warmup',
    'evaluation',
    'aggregation',
    'aggregationWindow',
    'aggregationAlignment',
    'aggregationMinimum',
    'interpolation',
    'limit',
    'period'
  ] as const;
  return { ...target, ...Object.fromEntries(fields.map((key) => [key, source[key]])) };
}
export function profileWithForms(
  profile: AnalysisProfile,
  forms: Record<string, ChannelForm>,
  channels: Channel[]
): AnalysisProfile {
  if (!profile.name.trim()) throw new Error('Enter a profile name.');
  const result: AnalysisProfile = structuredClone(profile);
  result.name = result.name.trim();
  for (const [key, form] of Object.entries(forms)) {
    try {
      result.channels[key] = channelSettings(
        form,
        channels.find((channel) => channel.key === key),
        profile.channels[key]
      );
    } catch (error) {
      throw new Error(`${key}: ${error instanceof Error ? error.message : String(error)}`);
    }
  }
  return result;
}
