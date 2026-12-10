import type { AnalysisProfile, Channel, TransformationFormula, TransformationStep } from './types';

export function transformationChannels(
  steps: TransformationStep[] | undefined,
  stored: Channel[],
  formulas: TransformationFormula[] = []
): Channel[] {
  const result: Channel[] = [];
  const keys = new Set(stored.map((item) => item.key));
  for (const step of steps ?? []) {
    const source = stored.find((item) => item.stream_key === step.stream);
    if (!source || !step.output || keys.has(step.output)) continue;
    const formula = formulas.find(
      (item) => item.id === step.formula && item.version === step.version
    );
    const units = step.output_units ?? formula?.output_units;
    result.push({
      key: step.output,
      instrument_key: source.instrument_key,
      stream_key: step.stream,
      long_name: formula?.name ?? step.output,
      units: units && units !== '*' ? units : null,
      value_type: 'float64',
      calibration: null,
      qc: {},
      interpolation: { method: 'none' },
      virtual: true
    });
    keys.add(step.output);
  }
  return result;
}

export function validateTransformationBindings(
  profile: AnalysisProfile,
  channels: Channel[]
): void {
  const seen = new Map<string, TransformationStep>();
  const stored = new Map(channels.map((channel) => [channel.key, channel]));
  for (const step of profile.transformations ?? []) {
    if (stored.has(step.output) || seen.has(step.output)) {
      throw new Error(`Transformation output ${step.output} conflicts with another channel.`);
    }
    if (!channels.some((channel) => channel.stream_key === step.stream)) {
      throw new Error(`${step.output} refers to a source stream outside this archive.`);
    }
    for (const key of Object.values(step.inputs)) {
      const input = stored.get(key) ?? seen.get(key);
      const stream = input && ('stream' in input ? input.stream : input.stream_key);
      if (
        !input ||
        stream !== step.stream ||
        (step.stage === 'transform' && input.stage === 'derived')
      ) {
        throw new Error(
          `${step.output} needs ${key} from the same source stream and an earlier calculation stage.`
        );
      }
    }
    seen.set(step.output, step);
  }
}
