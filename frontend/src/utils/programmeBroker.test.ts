import { describe, expect, it } from 'vitest';
import { programmeBrokerName, programmeBrokerSearchText } from './programmeBroker';

describe('programmeBrokerName', () => {
  it('prefers broker, then placing broker, then closing broker', () => {
    expect(programmeBrokerName({ broker: 'Aon', profile: { placingBroker: 'Guy Carpenter', closingBroker: 'Howden' } })).toBe('Aon');
    expect(programmeBrokerName({ broker: '  ', profile: { placingBroker: 'Guy Carpenter', closingBroker: 'Howden' } })).toBe(
      'Guy Carpenter',
    );
    expect(programmeBrokerName({ broker: '', profile: { closingBroker: 'Howden' } })).toBe('Howden');
    expect(programmeBrokerName({ broker: '', profile: {} })).toBe('');
  });

  it('keeps legacy placing and closing names searchable', () => {
    expect(
      programmeBrokerSearchText({
        broker: 'Guy Carpenter',
        profile: { placingBroker: 'Guy Carpenter', closingBroker: 'Howden' },
      }).toLowerCase(),
    ).toContain('howden');
  });
});
