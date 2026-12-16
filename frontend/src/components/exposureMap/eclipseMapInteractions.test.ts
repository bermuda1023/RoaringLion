// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dropRaster, rasterKey, syncRaster } from './imageryRaster';
import { buoyHoverHtml, obsIdwAt, renderWindPopupHtml, type InspectCell } from './eclipseWindInspect';
import {
  DRAWER_HEIGHT,
  DRAWER_HEIGHT_KEY,
  PANE_WIDTH_KEY,
  clampPane,
  drawerHeightLimit,
  fetchDrawerHeight,
  fetchPaneWidths,
  nextDrawerHeight,
  readDrawerHeight,
  readPaneWidths,
  writeDrawerHeight,
  writePaneWidths,
} from './paneLayout';

function fakeMap() {
  const sources = new Map<string, { type: 'raster'; tiles: string[]; setTiles: (tiles: string[]) => void }>();
  const layers = new Set<string>();
  const calls = { addSource: 0, addLayer: 0, removeSource: 0, removeLayer: 0, setTiles: 0 };
  const map = {
    getSource(id: string) {
      return sources.get(id);
    },
    getLayer(id: string) {
      return layers.has(id) ? { id } : undefined;
    },
    addSource(id: string, spec: { type: 'raster'; tiles: string[] }) {
      calls.addSource += 1;
      const src = {
        type: 'raster' as const,
        tiles: [...spec.tiles],
        setTiles(tiles: string[]) {
          calls.setTiles += 1;
          src.tiles = tiles;
        },
      };
      sources.set(id, src);
    },
    addLayer(layer: { id: string }) {
      calls.addLayer += 1;
      layers.add(layer.id);
    },
    removeSource(id: string) {
      calls.removeSource += 1;
      sources.delete(id);
    },
    removeLayer(id: string) {
      calls.removeLayer += 1;
      layers.delete(id);
    },
  };
  return { map: map as unknown as Parameters<typeof syncRaster>[0], calls, sources };
}

const cell: InspectCell = {
  windKt: 42,
  diff: 0,
  windDirDeg: 90,
  sources: 3,
  confidence: 0.72,
  nearestObsKm: 18,
  distScore: 0.9,
  countScore: 1,
  agreementScore: 0.8,
  contributorSpreadKt: 4.2,
  lat: 25,
  lon: -80,
};

describe('NEXRAD raster stays put', () => {
  it('does not drop or restack the layer when the tile URL is unchanged', () => {
    const { map, calls } = fakeMap();
    const tiles = 'https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/nexrad-n0q-900913/{z}/{x}/{y}.png?r=1';
    syncRaster(map, 'ee-live-radar', 'ee-live-radar', tiles, 7, 'Iowa Environmental Mesonet', 0.78);
    syncRaster(map, 'ee-live-radar', 'ee-live-radar', tiles, 7, 'Iowa Environmental Mesonet', 0.78);
    expect(calls.addSource).toBe(1);
    expect(calls.addLayer).toBe(1);
    expect(calls.removeSource).toBe(0);
    expect(calls.removeLayer).toBe(0);
    expect(rasterKey(tiles, 7, 'Iowa Environmental Mesonet')).toContain('nexrad');
    dropRaster(map, 'ee-live-radar', 'ee-live-radar');
    expect(calls.removeLayer).toBe(1);
  });

  it('swaps tiles in place when only the cache key changes', () => {
    const { map, calls } = fakeMap();
    syncRaster(map, 'ee-live-radar', 'ee-live-radar', 'https://example.test/a.png', 7, 'IEM', 0.78);
    syncRaster(map, 'ee-live-radar', 'ee-live-radar', 'https://example.test/b.png', 7, 'IEM', 0.78);
    expect(calls.addSource).toBe(1);
    expect(calls.setTiles).toBe(1);
    expect(calls.removeLayer).toBe(0);
    dropRaster(map, 'ee-live-radar', 'ee-live-radar');
  });
});

describe('Eclipse wind and buoy interactions', () => {
  it('shows the live buoy reading', () => {
    const html = buoyHoverHtml(
      {
        stationId: '41009',
        windKt: 28,
        gustKt: 34,
        pressureMb: 1004,
        observedAt: '2024-10-09T18:40:00Z',
      },
      'buoy',
    );
    expect(html).toContain('41009');
    expect(html).toContain('NDBC buoy');
    expect(html).toContain('28 kt');
    expect(html).toContain('1004 mb');
    expect(html).toContain('2024-10-09 18:40:00 UTC');
  });

  it('shows nearest-neighbor confidence on an observed wind click', () => {
    const html = renderWindPopupHtml(cell, null, false, 'observed', null);
    expect(html).toContain('HIGH');
    expect(html).toContain('72%');
    expect(html).toContain('nearest obs 18 km');
    expect(html).toContain('Score breakdown');
    expect(html).toContain('3 sources');
  });

  it('interpolates the click with the same IDW radius the generator uses', () => {
    const kt = obsIdwAt(25, -80, [
      { lat: 25, lon: -80, windKt: 40 },
      { lat: 30, lon: -90, windKt: 10 },
    ]);
    expect(kt).not.toBeNull();
    expect(kt!).toBeGreaterThan(30);
  });
});

describe('exposure pane sizes', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('persists dragged widths in the database without touching sessionStorage', async () => {
    const db = new Map<string, unknown>();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        const key = decodeURIComponent(url.split('/api/preferences/')[1] ?? '');
        if (method === 'PUT') {
          const parsed = JSON.parse(String(init?.body ?? '{}')) as { value: unknown };
          db.set(key, parsed.value);
          return new Response(JSON.stringify({ prefKey: key, value: parsed.value }), { status: 200 });
        }
        return new Response(JSON.stringify({ prefKey: key, value: db.get(key) ?? null }), { status: 200 });
      }),
    );

    expect(readPaneWidths()).toEqual({ left: 300, right: 320 });
    writePaneWidths({ left: clampPane(480, 220, 560), right: clampPane(900, 260, 640) });
    await Promise.resolve();
    expect(sessionStorage.getItem(PANE_WIDTH_KEY)).toBeNull();
    expect(localStorage.getItem(PANE_WIDTH_KEY)).toBeNull();
    expect(await fetchPaneWidths()).toEqual({ left: 480, right: 640 });
  });
});

describe('exposure drawer height', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
  });

  it('clamps the open panel between 150px and the map-safe share of the column', () => {
    expect(drawerHeightLimit(1000, 80)).toBe(680);
    expect(drawerHeightLimit(1000, 0)).toBe(760);
    expect(drawerHeightLimit(800, 40)).toBe(520);
    expect(drawerHeightLimit(360, 0)).toBe(DRAWER_HEIGHT.min);
    expect(nextDrawerHeight(DRAWER_HEIGHT.fallback, 16, 660)).toBe(336);
    expect(nextDrawerHeight(200, -80, 660)).toBe(DRAWER_HEIGHT.min);
    expect(nextDrawerHeight(640, 40, 660)).toBe(660);
    expect(readDrawerHeight()).toBe(DRAWER_HEIGHT.fallback);
  });

  it('persists the dragged height in the database without using browser storage', async () => {
    const db = new Map<string, unknown>();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        const key = decodeURIComponent(url.split('/api/preferences/')[1] ?? '');
        if (method === 'PUT') {
          const parsed = JSON.parse(String(init?.body ?? '{}')) as { value: unknown };
          db.set(key, parsed.value);
          return new Response(JSON.stringify({ prefKey: key, value: parsed.value }), { status: 200 });
        }
        return new Response(JSON.stringify({ prefKey: key, value: db.get(key) ?? null }), { status: 200 });
      }),
    );

    writeDrawerHeight(nextDrawerHeight(9000, 0, drawerHeightLimit(1200, 60)));
    await Promise.resolve();
    expect(localStorage.getItem(DRAWER_HEIGHT_KEY)).toBeNull();
    expect(sessionStorage.getItem(DRAWER_HEIGHT_KEY)).toBeNull();
    expect(await fetchDrawerHeight()).toBe(900);
    expect(await fetchDrawerHeight()).not.toBe(9000);
  });
});
