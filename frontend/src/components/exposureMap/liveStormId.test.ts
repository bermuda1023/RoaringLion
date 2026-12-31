import { describe, expect, it } from 'vitest';
import { liveFeedStormIdOf } from './liveStormId';

describe('liveFeedStormIdOf', () => {
  it('passes NHC and JMA storm ids through', () => {
    expect(liveFeedStormIdOf('AL092022')).toBe('AL092022');
    expect(liveFeedStormIdOf('ep012026')).toBe('ep012026');
    expect(liveFeedStormIdOf('TC2501')).toBe('TC2501');
    expect(liveFeedStormIdOf('  AL092022 ')).toBe('AL092022');
  });

  it('never sends a synthetic, historical or crafted id to the live feeds', () => {
    for (const id of [
      null,
      undefined,
      '',
      'SYN-HU-2026-014',
      'IAN_2022',
      'AL0920222',
      'AL09202',
      'A1092022',
      'TC',
      'TC123456789',
      'AL092022/../../admin',
      'AL092022?x=1',
      'AL092022#frag',
      '../AL092022',
      'AL092022\nTC2501',
      'ＡＬ092022',
      'AL٠٩٢٠٢٢',
    ]) {
      expect(liveFeedStormIdOf(id)).toBeNull();
    }
  });
});
