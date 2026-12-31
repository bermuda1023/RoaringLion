import { describe, expect, it } from 'vitest';

/**
 * The repo has no linter, so this test is the guard: it reads the app source
 * and fails when a new place starts writing HTML strings into the page without
 * a review. It does not prove a file is safe; it makes sure nobody adds a sink
 * without seeing the rule in `escapeHtml.ts`.
 */
const sources = import.meta.glob<string>('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });
const appFiles = Object.entries(sources).filter(([path]) => !/\.test\.tsx?$/.test(path));

/** Files allowed to hand a string to the browser as HTML, and why that is safe. */
const REVIEWED_HTML_SINKS: Record<string, string> = {
  '../components/ExposureMap.tsx': 'setHTML takes reconHoverHtml / vortexHoverHtml, which escape feed text',
  '../components/exposureMap/LiveWeatherOverlayLayer.tsx': 'takes the eclipseWindInspect builders, which escape feed text',
  '../components/exposureMap/ModelTrackLayer.tsx': 'setHTML takes modelTrackPopupHtml, which escapes feed text',
  '../components/exposureMap/StrikeProbabilityLayer.tsx': 'setHTML takes strikeProbabilityPopupHtml, which escapes feed text',
  '../components/exposureMap/TWOLayer.tsx': 'setHTML takes gtwoPopupHtml, which escapes feed text',
  '../components/exposureMap/eclipseWindInspect.ts': 'DraggablePopup shows the wind popup, built from numbers and fixed labels',
};

/** Chart files whose tooltip markup holds only numbers and fixed labels. */
const NUMBERS_ONLY_TOOLTIPS = new Set(['../components/DealRocProfile.tsx']);

const HTML_SINK = /\.setHTML\(|\.innerHTML\b|\.outerHTML\b|insertAdjacentHTML|dangerouslySetInnerHTML|document\.write|srcDoc/;
const MARKUP_IN_STRING = /[`'"][^`'"\n]*<\/?(b|br|strong|span|div|i|em|code)\b[^`'"\n]*[`'"]/;

describe('HTML sinks in the app source', () => {
  it('reads the source tree', () => {
    expect(appFiles.length).toBeGreaterThan(100);
    expect(sources['./escapeHtml.ts']).toContain('export function escapeHtml');
  });

  it('only reviewed files write an HTML string into the page', () => {
    const found = appFiles.filter(([, text]) => HTML_SINK.test(text)).map(([path]) => path).sort();
    // A new file here must escape every data value with escapeHtml, then be added to the list with the reason.
    expect(found).toEqual(Object.keys(REVIEWED_HTML_SINKS).sort());
  });

  it('every chart file that builds tooltip markup uses escapeHtml', () => {
    const missing = appFiles
      .filter(([, text]) => /from 'echarts'/.test(text) && MARKUP_IN_STRING.test(text))
      .filter(([path, text]) => !NUMBERS_ONLY_TOOLTIPS.has(path) && !/import \{[^}]*\bescapeHtml\b[^}]*\} from '[./]+\/utils\/escapeHtml'/.test(text))
      .map(([path]) => path);
    expect(missing).toEqual([]);
  });

  it('the popup builders escape through the shared helper', () => {
    for (const path of ['../components/exposureMap/layerPopupHtml.ts', '../components/exposureMap/eclipseWindInspect.ts']) {
      expect(sources[path]).toMatch(/import \{[^}]*\bescapeHtml\b[^}]*\} from '\.\.\/\.\.\/utils\/escapeHtml'/);
    }
  });
});
