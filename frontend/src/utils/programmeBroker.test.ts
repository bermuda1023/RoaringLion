import { describe, expect, it } from 'vitest';
import { programmeBrokerName } from './programmeBroker';

describe('programmeBrokerName', () => {
  it('prefers broker, then placing broker, then closing broker', () => {
    expect(programmeBrokerName({ broker: 'Aon', profile: { placingBroker: 'Guy Carpenter', closingBroker: 'Howden' } })).toBe('Aon');
    expect(programmeBrokerName({ broker: '  ', profile: { placingBroker: 'Guy Carpenter', closingBroker: 'Howden' } })).toBe(
      'Guy Carpenter',
    );
    expect(programmeBrokerName({ broker: '', profile: { closingBroker: 'Howden' } })).toBe('Howden');
    expect(programmeBrokerName({ broker: '', profile: {} })).toBe('');
  });
});
