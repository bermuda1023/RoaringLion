import { describe, expect, it } from 'vitest';
import { isMarketingLocation } from './location';

describe('isMarketingLocation', () => {
  it('keeps the bare front door and in-page anchors on the homepage', () => {
    expect(isMarketingLocation({ pathname: '/', hash: '' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#story' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#STORY' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#views' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#hedge' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#desk' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#platform' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#tour-structuring' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#top' })).toBe(true);
    expect(isMarketingLocation({ pathname: '/', hash: '#models' })).toBe(true);
  });

  it('sends programme links, platform paths, and legacy hashes to the app', () => {
    const appLocations = [
      { pathname: '/structuring', hash: '' },
      { pathname: '/exposuremap', hash: '' },
      { pathname: '/exposuremap/portfolio', hash: '' },
      { pathname: '/prog-farmers-us-27/structuring', hash: '' },
      { pathname: '/prog-farmers-us-27/exposuremap', hash: '' },
      { pathname: '/prog-farmers-us-27/contracts/burnclaims', hash: '' },
      { pathname: '/contracts', hash: '' },
      { pathname: '/submissions', hash: '' },
      { pathname: '/burn', hash: '' },
      { pathname: '/portfolio', hash: '' },
      { pathname: '/portfolio/compare', hash: '' },
      { pathname: '/planning', hash: '' },
      { pathname: '/planning/plan-2028-q1', hash: '' },
      { pathname: '/optimizer', hash: '' },
      { pathname: '/optimizer/results', hash: '' },
      { pathname: '/optimizer/portfolio', hash: '' },
      { pathname: '/retro', hash: '' },
      { pathname: '/simulations', hash: '' },
      { pathname: '/models', hash: '' },
      { pathname: '/audit', hash: '' },
      { pathname: '/', hash: '#optimizer' },
      { pathname: '/', hash: '#deterministic' },
      { pathname: '/', hash: '#burnclaims' },
      { pathname: '/', hash: '#/structuring' },
    ];
    for (const loc of appLocations) {
      expect(isMarketingLocation(loc), JSON.stringify(loc)).toBe(false);
    }
  });
});
