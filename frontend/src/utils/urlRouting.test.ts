import { describe, expect, it } from 'vitest';
import { buildAppPath, parseAppLocation } from './urlRouting';

describe('urlRouting', () => {
  it('parses root path to Structuring Studio chooser without redirecting', () => {
    expect(parseAppLocation({ pathname: '/', hash: '' })).toEqual({
      route: { tab: 'dag', programmeId: null, subView: null },
      redirectTo: null,
    });
  });

  it('parses shareable programme URLs like /<programmeId>/exposuremap and /<programmeId>/structuring', () => {
    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/exposuremap', hash: '' })).toEqual({
      route: { tab: 'exposure', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/structuring', hash: '' })).toEqual({
      route: { tab: 'dag', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/models', hash: '' })).toEqual({
      route: { tab: 'modelsops', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: null,
    });
  });

  it('parses contract dossier and sub-tab deep links', () => {
    expect(parseAppLocation({ pathname: '/contracts', hash: '' })).toEqual({
      route: { tab: 'cms', programmeId: null, subView: null },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/contracts', hash: '' })).toEqual({
      route: { tab: 'cms', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/contracts/burnclaims', hash: '' })).toEqual({
      route: { tab: 'cms', programmeId: 'prog-farmers-us-27', subView: 'burnclaims' },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/contracts/exposure', hash: '' })).toEqual({
      route: { tab: 'cms', programmeId: 'prog-farmers-us-27', subView: 'exposure' },
      redirectTo: null,
    });
  });

  it('disambiguates page sub-views like /optimizer/portfolio and /exposuremap/portfolio from programme routes', () => {
    expect(parseAppLocation({ pathname: '/optimizer/portfolio', hash: '' })).toEqual({
      route: { tab: 'optimizer', programmeId: null, subView: 'portfolio' },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/optimizer/results', hash: '' })).toEqual({
      route: { tab: 'optimizer', programmeId: null, subView: 'results' },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/exposuremap/portfolio', hash: '' })).toEqual({
      route: { tab: 'exposure', programmeId: null, subView: 'portfolio' },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/exposuremap/portfolio', hash: '' })).toEqual({
      route: { tab: 'exposure', programmeId: 'prog-farmers-us-27', subView: 'portfolio' },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/portfolio/compare', hash: '' })).toEqual({
      route: { tab: 'portfolio', programmeId: null, subView: 'compare' },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/planning', hash: '' })).toEqual({
      route: { tab: 'planning', programmeId: null, subView: null },
      redirectTo: null,
    });

    expect(parseAppLocation({ pathname: '/planning/plan-2028-q1', hash: '' })).toEqual({
      route: { tab: 'planning', programmeId: null, subView: 'plan-2028-q1' },
      redirectTo: null,
    });
  });

  it('normalizes shorthand, reversed, and legacy hash URLs to canonical paths', () => {
    expect(parseAppLocation({ pathname: '/prog-farmers-us-27', hash: '' })).toEqual({
      route: { tab: 'dag', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: '/prog-farmers-us-27/structuring',
    });

    expect(parseAppLocation({ pathname: '/structuring/prog-farmers-us-27', hash: '' })).toEqual({
      route: { tab: 'dag', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: '/prog-farmers-us-27/structuring',
    });

    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/exposure', hash: '' })).toEqual({
      route: { tab: 'exposure', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: '/prog-farmers-us-27/exposuremap',
    });

    expect(parseAppLocation({ pathname: '/', hash: '#optimizer' })).toEqual({
      route: { tab: 'optimizer', programmeId: null, subView: null },
      redirectTo: '/optimizer',
    });

    expect(parseAppLocation({ pathname: '/', hash: '#deterministic' })).toEqual({
      route: { tab: 'exposure', programmeId: null, subView: null },
      redirectTo: '/exposuremap',
    });

    expect(parseAppLocation({ pathname: '/', hash: '#burnclaims' })).toEqual({
      route: { tab: 'cms', programmeId: null, subView: null },
      redirectTo: '/contracts',
    });
  });

  it('builds canonical paths cleanly and omits default sub-views', () => {
    expect(buildAppPath({ tab: 'dag', programmeId: 'prog-farmers-us-27', subView: null })).toBe(
      '/prog-farmers-us-27/structuring',
    );
    expect(buildAppPath({ tab: 'exposure', programmeId: 'prog-farmers-us-27', subView: 'deal' })).toBe(
      '/prog-farmers-us-27/exposuremap',
    );
    expect(buildAppPath({ tab: 'exposure', programmeId: 'prog-farmers-us-27', subView: 'portfolio' })).toBe(
      '/prog-farmers-us-27/exposuremap/portfolio',
    );
    expect(buildAppPath({ tab: 'cms', programmeId: 'prog-farmers-us-27', subView: 'profile' })).toBe(
      '/prog-farmers-us-27/contracts',
    );
    expect(buildAppPath({ tab: 'cms', programmeId: 'prog-farmers-us-27', subView: 'pricing' })).toBe(
      '/prog-farmers-us-27/contracts/pricing',
    );
    expect(buildAppPath({ tab: 'optimizer', programmeId: 'prog-farmers-us-27', subView: 'config' })).toBe(
      '/optimizer',
    );
    expect(buildAppPath({ tab: 'allocation', programmeId: null, subView: null })).toBe('/retro');
    expect(buildAppPath({ tab: 'simsets', programmeId: null, subView: null })).toBe('/simulations');
    expect(buildAppPath({ tab: 'benchmarks', programmeId: null, subView: null })).toBe('/audit');
    expect(buildAppPath({ tab: 'submissions', programmeId: null, subView: null })).toBe('/submissions');
    expect(buildAppPath({ tab: 'submissions', programmeId: 'prog-farmers-us-27', subView: null })).toBe(
      '/prog-farmers-us-27/submissions',
    );
    expect(buildAppPath({ tab: 'aisettings', programmeId: 'prog-farmers-us-27', subView: null })).toBe('/settings');
  });

  it('keeps legacy submission and contract links, and accepts the Programs alias', () => {
    expect(parseAppLocation({ pathname: '/submissions', hash: '' })).toEqual({
      route: { tab: 'submissions', programmeId: null, subView: null },
      redirectTo: null,
    });
    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/submissions', hash: '' })).toEqual({
      route: { tab: 'submissions', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: null,
    });
    expect(parseAppLocation({ pathname: '/intake', hash: '' })).toEqual({
      route: { tab: 'submissions', programmeId: null, subView: null },
      redirectTo: '/submissions',
    });
    expect(parseAppLocation({ pathname: '/submissions/prog-farmers-us-27', hash: '' })).toEqual({
      route: { tab: 'submissions', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: '/prog-farmers-us-27/submissions',
    });
    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/intake', hash: '' })).toEqual({
      route: { tab: 'submissions', programmeId: 'prog-farmers-us-27', subView: null },
      redirectTo: '/prog-farmers-us-27/submissions',
    });
    expect(parseAppLocation({ pathname: '/programs', hash: '' })).toEqual({
      route: { tab: 'cms', programmeId: null, subView: null },
      redirectTo: '/contracts',
    });
    expect(parseAppLocation({ pathname: '/prog-farmers-us-27/programs/pricing', hash: '' })).toEqual({
      route: { tab: 'cms', programmeId: 'prog-farmers-us-27', subView: 'pricing' },
      redirectTo: '/prog-farmers-us-27/contracts/pricing',
    });
    expect(parseAppLocation({ pathname: '/settings', hash: '' })).toEqual({
      route: { tab: 'aisettings', programmeId: null, subView: null },
      redirectTo: null,
    });
    expect(parseAppLocation({ pathname: '/ai-settings', hash: '' })).toEqual({
      route: { tab: 'aisettings', programmeId: null, subView: null },
      redirectTo: '/settings',
    });
  });
});
