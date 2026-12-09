import { describe, expect, it } from 'vitest';
import { mintLayerId, unusedLayerId } from './layerIdentity';

describe('mintLayerId', () => {
  it('embeds the programme id and 12 hex characters', () => {
    const id = mintLayerId('prog-farmers-us-27');
    expect(id).toMatch(/^lyr-prog-farmers-us-27-[0-9a-f]{12}$/);
  });

  it('does not reuse an id already on the graph', () => {
    const taken = mintLayerId('prog-a');
    const used = new Set([taken]);
    expect(unusedLayerId('prog-a', used)).not.toBe(taken);
  });
});
