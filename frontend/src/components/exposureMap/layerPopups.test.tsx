// @vitest-environment jsdom
/**
 * The storm layers build their hover popups from upstream feed text (NHC
 * outlook descriptions, ATCF model labels, county names). Mapbox `setHTML`
 * renders that string as HTML, so markup in the feed must come out as text.
 */
import { cleanup, render } from '@testing-library/react';
import type { Map as MbMap } from 'mapbox-gl';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { watchHoverHtml } from './eclipseWindInspect';
import { gtwoPopupHtml, modelTrackPopupHtml, strikeProbabilityPopupHtml } from './layerPopupHtml';
import { ModelTrackLayer } from './ModelTrackLayer';
import { StrikeProbabilityLayer } from './StrikeProbabilityLayer';
import { TWOLayer } from './TWOLayer';

// Stands in for mapboxgl.Popup: like the real one, setHTML parses the string into the page.
vi.mock('mapbox-gl', () => {
  class Popup {
    private el = document.createElement('div');
    setLngLat() {
      return this;
    }
    setHTML(html: string) {
      this.el.className = 'test-popup';
      this.el.innerHTML = html;
      return this;
    }
    addTo() {
      document.body.appendChild(this.el);
      return this;
    }
    remove() {
      this.el.remove();
      return this;
    }
  }
  return { default: { Popup } };
});

const HOSTILE = '<img src=x onerror=alert(1)>';

function parse(html: string): HTMLDivElement {
  const box = document.createElement('div');
  box.innerHTML = html;
  return box;
}

function expectNoLiveMarkup(box: Element) {
  expect(box.querySelector('img')).toBeNull();
  expect(box.querySelector('script')).toBeNull();
  expect(box.querySelector('[onerror]')).toBeNull();
  expect(box.querySelector('[onmouseover]')).toBeNull();
}

type Handler = (event: unknown) => void;

function fakeMap() {
  const layers = new Set<string>();
  const handlers = new Map<string, Handler>();
  const canvas = document.createElement('canvas');
  const map = {
    isStyleLoaded: () => true,
    getSource: () => undefined,
    addSource: () => undefined,
    getLayer: (id: string) => (layers.has(id) ? { id } : undefined),
    addLayer: (layer: { id: string }) => {
      layers.add(layer.id);
    },
    setLayoutProperty: () => undefined,
    getCanvas: () => canvas,
    once: () => undefined,
    on: (event: string, layerId: string, handler: Handler) => {
      handlers.set(`${event}:${layerId}`, handler);
    },
    off: () => undefined,
  };
  const hover = (layerId: string, properties: Record<string, unknown>) => {
    const handler = handlers.get(`mouseenter:${layerId}`);
    if (!handler) throw new Error(`no hover handler on ${layerId}`);
    handler({ lngLat: { lng: -80, lat: 25 }, features: [{ properties }] });
    return document.body.querySelector('.test-popup') as HTMLElement;
  };
  return { map: map as unknown as MbMap, hover };
}

afterEach(() => {
  cleanup();
  document.body.innerHTML = '';
});

describe('storm layer popup HTML', () => {
  it('GTWO popup shows feed markup as text and keeps the swatch', () => {
    const box = parse(
      gtwoPopupHtml({
        label: HOSTILE,
        chancePct: '70<script>alert(2)</script>',
        chanceBucket: '<b onmouseover=alert(3)>high</b>',
        color: 'red"><img src=x onerror=alert(4)>',
        description: `Showers near the Yucatan. ${HOSTILE}`,
      }),
    );
    expectNoLiveMarkup(box);
    expect(box.querySelector('strong')?.textContent).toBe(HOSTILE);
    expect(box.textContent).toContain('70<script>alert(2)</script>%');
    expect(box.textContent).toContain('(<b onmouseover=alert(3)>high</b>)');
    expect(box.textContent).toContain(`Showers near the Yucatan. ${HOSTILE}`);
    // A colour that is not a plain colour is replaced, so it cannot add CSS or close the attribute.
    expect((box.querySelector('span') as HTMLElement).style.background).toBe('rgb(148, 163, 184)');
  });

  it('GTWO popup reads the same as before for an ordinary area', () => {
    const html = gtwoPopupHtml({
      label: 'Disturbance 1',
      chancePct: 70,
      chanceBucket: 'high',
      color: '#dc2626',
      description: 'A tropical wave over the central Atlantic.',
    });
    expect(html).toContain('background:#dc2626');
    expect(html).toContain('<strong>Disturbance 1</strong>');
    expect(html).toContain('<div><strong>70%</strong> (high) · 7-day formation</div>');
    expect(html).toContain('<div style="color:#475569;font-size:10px;margin-top:2px">A tropical wave over the central Atlantic.</div>');
    expect(gtwoPopupHtml({})).toContain('<strong>GTWO Area</strong>');
    expect(gtwoPopupHtml({})).toContain('<strong>0%</strong> (none)');
  });

  it('model track popup shows feed markup as text', () => {
    const box = parse(modelTrackPopupHtml({ label: HOSTILE, techId: '<svg onload=alert(2)>', maxHours: '<i>120</i>' }, '#dc2626'));
    expectNoLiveMarkup(box);
    expect(box.querySelector('svg')).toBeNull();
    expect(box.querySelector('i')).toBeNull();
    expect(box.querySelector('strong')?.textContent).toBe(HOSTILE);
    expect(box.querySelector('code')?.textContent).toBe('<svg onload=alert(2)>');
  });

  it('model track popup reads the same as before for an ordinary track', () => {
    const html = modelTrackPopupHtml({ label: 'GFS', techId: 'AVNO', maxHours: 120 }, '#dc2626');
    expect(html).toContain('background:#dc2626');
    expect(html).toContain('<strong>GFS</strong>');
    expect(html).toContain('Tech: <code>AVNO</code> · T+120h');
    expect(modelTrackPopupHtml({ techId: 'AVNO' }, undefined)).toContain('<strong>AVNO</strong>');
    expect(modelTrackPopupHtml({ techId: 'AVNO' }, undefined)).toContain('background:#94a3b8');
  });

  it('strike probability popup shows feed markup as text', () => {
    const box = parse(
      strikeProbabilityPopupHtml({
        name: HOSTILE,
        stateUsps: '<script>alert(2)</script>',
        strikeProbability: '<img src=x onerror=alert(3)>',
        memberCount: '<img src=x onerror=alert(4)>',
        ensembleTotal: '<img src=x onerror=alert(5)>',
        maxIntensityKt: '<img src=x onerror=alert(6)>',
      }),
    );
    expectNoLiveMarkup(box);
    expect(box.textContent).toContain(`${HOSTILE}, <script>alert(2)</script>`);
    expect(box.textContent).toContain('P(strike): NaN%');
  });

  it('strike probability popup reads the same as before for an ordinary county', () => {
    const html = strikeProbabilityPopupHtml({
      name: 'Miami-Dade',
      stateUsps: 'FL',
      strikeProbability: 0.42,
      memberCount: 13,
      ensembleTotal: 31,
      maxIntensityKt: 95,
    });
    expect(html).toContain('<div style="font-weight:700">Miami-Dade, FL</div>');
    expect(html).toContain('P(strike): <strong>42%</strong> · 13/31 members');
    expect(html).toContain('Peak intensity: 95 kt');
  });

  it('watch popup keeps its colour and refuses one that carries more CSS', () => {
    expect(watchHoverHtml({ event: 'Hurricane Warning', color: '#ec4899' })).toContain('background:#ec4899');
    const box = parse(watchHoverHtml({ event: HOSTILE, color: 'red;background:url(https://evil.example/x)', headline: HOSTILE }));
    expectNoLiveMarkup(box);
    expect(box.querySelector('strong')?.textContent).toBe(HOSTILE);
    expect((box.querySelector('span') as HTMLElement).style.background).toBe('rgb(219, 39, 119)');
  });
});

describe('storm layers on hover', () => {
  it('TWOLayer puts a hostile outlook label and description on the page as text', () => {
    const { map, hover } = fakeMap();
    render(<TWOLayer map={map} show data={null} />);
    const popup = hover('ee-gtwo-areas-fill', {
      label: HOSTILE,
      chancePct: 40,
      chanceBucket: 'medium',
      color: '#f97316',
      description: `Development is possible. ${HOSTILE}`,
    });
    expectNoLiveMarkup(document.body);
    expect(popup.querySelector('strong')?.textContent).toBe(HOSTILE);
    expect(popup.textContent).toContain(`Development is possible. ${HOSTILE}`);
    expect(popup.textContent).toContain('40% (medium) · 7-day formation');
  });

  it('TWOLayer shows an ordinary outlook area unchanged', () => {
    const { map, hover } = fakeMap();
    render(<TWOLayer map={map} show data={null} />);
    const popup = hover('ee-gtwo-areas-fill', {
      label: 'Disturbance 1',
      chancePct: 40,
      chanceBucket: 'medium',
      color: '#f97316',
      description: 'Development is possible.',
    });
    expect(popup.querySelector('strong')?.textContent).toBe('Disturbance 1');
    expect((popup.querySelector('span') as HTMLElement).style.background).toBe('rgb(249, 115, 22)');
    expect(popup.textContent).toContain('Development is possible.');
  });

  it('ModelTrackLayer puts a hostile model label on the page as text', () => {
    const { map, hover } = fakeMap();
    render(<ModelTrackLayer map={map} show data={null} />);
    const popup = hover('ee-model-tracks-line', { label: HOSTILE, techId: HOSTILE, family: 'constructor', maxHours: 96 });
    expectNoLiveMarkup(document.body);
    expect(popup.querySelector('strong')?.textContent).toBe(HOSTILE);
    expect(popup.querySelector('code')?.textContent).toBe(HOSTILE);
    // A family that is not one of ours gets the neutral swatch, not text from the feed.
    expect((popup.querySelector('span') as HTMLElement).style.background).toBe('rgb(148, 163, 184)');
  });

  it('ModelTrackLayer shows an ordinary track with its family colour', () => {
    const { map, hover } = fakeMap();
    render(<ModelTrackLayer map={map} show data={null} />);
    const popup = hover('ee-model-tracks-line', { label: 'GFS', techId: 'AVNO', family: 'gfs_det', maxHours: 120 });
    expect(popup.querySelector('strong')?.textContent).toBe('GFS');
    expect((popup.querySelector('span') as HTMLElement).style.background).toBe('rgb(220, 38, 38)');
    expect(popup.textContent).toContain('Tech: AVNO · T+120h');
  });

  it('StrikeProbabilityLayer puts a hostile county name on the page as text', () => {
    const { map, hover } = fakeMap();
    render(<StrikeProbabilityLayer map={map} show data={null} />);
    const popup = hover('ee-ensemble-strike-circle', {
      name: HOSTILE,
      stateUsps: 'FL',
      strikeProbability: 0.42,
      memberCount: 13,
      ensembleTotal: 31,
      maxIntensityKt: 95,
    });
    expectNoLiveMarkup(document.body);
    expect(popup.textContent).toContain(`${HOSTILE}, FL`);
    expect(popup.textContent).toContain('P(strike): 42% · 13/31 members');
  });
});
