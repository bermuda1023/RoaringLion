// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ExposureMap,
  resolveActiveChoroplethLayer,
  resolveChoroplethLayerConfig,
} from '../components/ExposureMap';
import { placeLevel, stateNameFromUsps } from '../components/exposureMap/fipsToUsps';
import { resolveEdmDatabaseName } from './CatModelsAndOps';
import { ExposureEclipseWorkbench } from './ExposureEclipseWorkbench';
import { colorForValue, divergingStops, quantileStops } from '../utils/exposureColorRamp';
import type { ProgrammeDeal } from '../types/contracts';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('exposureColorRamp (ported from ExposureEclipse)', () => {
  it('builds strictly ascending quantile stops and maps values deterministically', () => {
    const stops = quantileStops([100, 250, 500, 1200, 4500]);
    expect(stops.length).toBe(5);
    for (let i = 1; i < stops.length; i++) {
      expect(stops[i].value).toBeGreaterThan(stops[i - 1].value);
    }
    expect(colorForValue(100, stops)).toBe(stops[0].color);
    expect(colorForValue(5000, stops)).toBe(stops[4].color);
    expect(colorForValue(null, stops)).toBe('#dddddd');
  });

  it('builds symmetric diverging stops around zero for YoY metrics', () => {
    const stops = divergingStops([-12, 4, 20]);
    expect(stops.length).toBe(7);
    expect(stops[0].value).toBe(-20);
    expect(stops[3].value).toBe(0);
    expect(stops[6].value).toBe(20);
  });
});

describe('ExposureMap', () => {
  it('renders exposure zones, merges multi-peril geographies, and displays legend', () => {
    render(
      <ExposureMap
        currency="USD"
        title="Farmers Group — Deal Exposure Map"
        points={[
          {
            geographyId: 'US-FL-12086',
            name: 'Miami-Dade, FL',
            country: 'US',
            region: 'US-FL',
            lat: 25.76,
            lon: -80.19,
            tivM: 4200,
            locationCount: 11666,
            peril: 'WS',
          },
          {
            geographyId: 'US-TX-48201',
            name: 'Harris, TX',
            country: 'US',
            region: 'US-TX',
            lat: 29.76,
            lon: -95.37,
            tivM: 2800,
            locationCount: 7777,
            peril: 'WS',
          },
        ]}
      />,
    );
    expect(screen.getByText(/Farmers Group — Deal Exposure Map \(2 zones\)/)).toBeTruthy();
    expect(screen.getByRole('img', { name: 'Farmers Group — Deal Exposure Map' })).toBeTruthy();
    expect(screen.getByText(/TIV Scale \(USD\)/)).toBeTruthy();
  });

  it('scales the legend to the state grain on screen, not the raw zone TIV', () => {
    render(
      <ExposureMap
        currency="USD"
        title="Legend grain"
        points={[
          {
            geographyId: 'US-FL-12086',
            name: 'Miami-Dade, FL',
            country: 'US',
            region: 'US-FL',
            lat: 25.76,
            lon: -80.19,
            tivM: 4200,
            locationCount: 1,
          },
          {
            geographyId: 'US-FL-12011',
            name: 'Broward, FL',
            country: 'US',
            region: 'US-FL',
            lat: 26.15,
            lon: -80.25,
            tivM: 800,
            locationCount: 1,
          },
          {
            geographyId: 'US-TX-48201',
            name: 'Harris, TX',
            country: 'US',
            region: 'US-TX',
            lat: 29.76,
            lon: -95.37,
            tivM: 2800,
            locationCount: 1,
          },
        ]}
      />,
    );
    const legend = screen.getByText(/TIV Scale \(USD\)/).parentElement;
    expect(legend?.textContent).toContain('$5.0B');
    expect(legend?.textContent).toContain('$2.8B');
    expect(legend?.textContent).not.toContain('$800m');
    expect(legend?.textContent).not.toContain('$4.2B');
  });
});

describe('exposure map geography labels', () => {
  it('names rolled-up states and keeps non-US places off the county grain', () => {
    expect(stateNameFromUsps('FL')).toBe('Florida');
    expect(stateNameFromUsps('TX')).toBe('Texas');
    expect(placeLevel('US-FL')).toBe('state');
    expect(placeLevel('US-FL-12086')).toBe('county');
    expect(placeLevel('EU-UK-LN')).toBe('zone');
    expect(placeLevel('JP-13')).toBe('region');
    expect(placeLevel('AU-QLD-BNE')).toBe('zone');
  });
});

describe('ExposureEclipseWorkbench regression (Bugbot #2 & #3)', () => {
  it('switches presets cleanly when changing programmes and scopes results to selected programme', async () => {
    const pushPayloads: any[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/exposure/presets')) {
        return new Response(
          JSON.stringify([
            {
              presetId: 'preset-ian-2022',
              name: 'Hurricane Ian (Cat 4 FL Landfall)',
              category: 'Cat 4 Hurricane',
              peril: 'WS',
              regionPerils: ['US-FL-WS'],
              windMph: 150,
              defaultDamageRatio: 0.042,
              exposedFraction: 0.45,
              description: 'FL Wind',
            },
            {
              presetId: 'preset-ca-eq-m72',
              name: 'California Hayward/SoCal M7.2 Earthquake',
              category: 'M7.2 Earthquake',
              peril: 'EQ',
              regionPerils: ['US-CA-EQ'],
              windMph: null,
              defaultDamageRatio: 0.035,
              exposedFraction: 0.42,
              description: 'CA EQ',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/programmes/prog-fl')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-fl',
            exposureEclipseProgrammeId: 'ee-prog-fl',
            cedentId: 'ced-fl',
            cedentName: 'Florida Mutual',
            programmeName: 'FL Wind XL',
            treatyYear: 2027,
            office: 'BDA',
            status: 'BOUND',
            structure: 'OCC_XL',
            currency: 'USD',
            serverName: 'BERMUDA-SQL01',
            edmDatabaseName: 'EDM_FL_2027',
            ertStatus: 'ERT_READY',
            totalTivM: 10000,
            priorTivM: null,
            yoyTivChangePct: null,
            locationCount: 25000,
            limitM: 50,
            attachmentM: 80,
            signedLine: 1,
            regionPerils: ['US-FL-WS'],
            perils: ['WS'],
            granularTivM: { 'US-FL-WS': 10000 },
            segmentTivM: { RESIDENTIAL: 6000, COMMERCIAL: 4000 },
            linkedEdmDatabaseName: null,
            linkedViaCatModelJob: null,
            geographies: [],
            constructionMix: {},
            distanceToCoastMix: {},
            layers: [{ layerId: 'l1', layerCode: 'L1', layerType: 'OCC_XL', name: '1st FL XL', attachmentM: 80, limitM: 50, signedLine: 1 }],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/programmes/prog-ca')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-ca',
            exposureEclipseProgrammeId: 'ee-prog-ca',
            cedentId: 'ced-ca',
            cedentName: 'Golden Gate EQ',
            programmeName: 'CA EQ Tower',
            treatyYear: 2027,
            office: 'BDA',
            status: 'BOUND',
            structure: 'OCC_XL',
            currency: 'USD',
            serverName: 'BERMUDA-SQL01',
            edmDatabaseName: 'EDM_CA_2027',
            ertStatus: 'ERT_READY',
            totalTivM: 12000,
            priorTivM: null,
            yoyTivChangePct: null,
            locationCount: 30000,
            limitM: 60,
            attachmentM: 100,
            signedLine: 1,
            regionPerils: ['US-CA-EQ'],
            perils: ['EQ'],
            granularTivM: { 'US-CA-EQ': 12000 },
            segmentTivM: { RESIDENTIAL: 7000, COMMERCIAL: 5000 },
            linkedEdmDatabaseName: null,
            linkedViaCatModelJob: null,
            geographies: [],
            constructionMix: {},
            distanceToCoastMix: {},
            layers: [{ layerId: 'l-ca', layerCode: 'L1', layerType: 'OCC_XL', name: '1st CA EQ XL', attachmentM: 100, limitM: 60, signedLine: 1 }],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/push-through-layers')) {
        const body = JSON.parse(String(init?.body ?? '{}'));
        pushPayloads.push(body);
        return new Response(
          JSON.stringify({
            programmeId: body.programmeId,
            cedentName: body.programmeId === 'prog-ca' ? 'Golden Gate EQ' : 'Florida Mutual',
            programmeName: body.programmeId === 'prog-ca' ? 'CA EQ Tower' : 'FL Wind XL',
            exposureEclipseProgrammeId: `ee-${body.programmeId}`,
            currency: 'USD',
            mode: body.mode,
            curveSetId: 'calibrated-20261020',
            curveSetLabel: 'Calibrated',
            regionPerilsEvaluated: body.programmeId === 'prog-ca' ? ['US-CA-EQ'] : ['US-FL-WS'],
            totalTivM: 12000,
            exposedTivM: 5040,
            exposedFraction: body.exposedFraction,
            effectiveDamageRatio: 0.035,
            groundUpLossM: 176.4,
            lossBandM: { mean: 176.4, p10: 60, p50: 120, p90: 350 },
            tivBySegmentM: {},
            tivByRegionPerilM: {},
            scenarios: [
              {
                label: body.presetId,
                tivM: 5040,
                damageRatio: 0.035,
                groundUpLossM: 176.4,
                totalCededM: 60,
                cedentNetLossM: 116.4,
                layers: [
                  {
                    layerId: 'l1',
                    layerCode: 'L1',
                    layerType: 'OCC_XL',
                    name: body.programmeId === 'prog-ca' ? '1st CA EQ XL' : '1st FL XL',
                    deductibleM: 100,
                    limitM: 60,
                    share: 1,
                    lossToLayerM: 60,
                    cededLossM: 60,
                    exhausted: true,
                  },
                ],
              },
            ],
            payoutSweep: [],
            deterministicTrace: null,
            notes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 404 });
    });

    const progs = [
      { programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' },
      { programmeId: 'prog-ca', cedentName: 'Golden Gate EQ', programmeName: 'CA EQ Tower', treatyYear: 2027, status: 'BOUND' },
    ] as unknown as ProgrammeDeal[];

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench programmes={progs} selectedProgId="prog-fl" onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await screen.findByTestId('ee-active-programme-card');
    expect(pushPayloads).toHaveLength(0);

    fireEvent.click(screen.getByRole('button', { name: 'Deterministic Layer Calc' }));
    fireEvent.click(screen.getByTestId('ee-push-layers-btn'));

    await waitFor(() => {
      expect(pushPayloads.some((p) => p.programmeId === 'prog-fl' && p.presetId === 'preset-ian-2022')).toBe(true);
    });

    // Switch to California EQ programme. Opening the deal does not price a preset on its own.
    rerender(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench programmes={progs} selectedProgId="prog-ca" onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('42')).toBeTruthy();
    });
    expect(pushPayloads.some((p) => p.programmeId === 'prog-ca')).toBe(false);

    fireEvent.click(screen.getByTestId('ee-push-layers-btn'));

    await waitFor(() => {
      expect(pushPayloads.some((p) => p.programmeId === 'prog-ca')).toBe(true);
    });

    // An explicit push for prog-ca uses the California EQ preset, not the previous deal's FL hurricane preset.
    const caCalls = pushPayloads.filter((p) => p.programmeId === 'prog-ca');
    expect(caCalls.length).toBeGreaterThan(0);
    for (const call of caCalls) {
      expect(call.presetId).toBe('preset-ca-eq-m72');
      expect(call.exposedFraction).toBeCloseTo(0.42, 4);
    }

    const exposedInput = screen.getByDisplayValue('42') as HTMLInputElement;
    fireEvent.change(exposedInput, { target: { value: '60' } });
    expect(exposedInput.value).toBe('60');
    fireEvent.click(screen.getByTestId('ee-push-layers-btn'));

    await waitFor(() => {
      const latestCa = pushPayloads.filter((p) => p.programmeId === 'prog-ca').at(-1);
      expect(latestCa?.exposedFraction).toBeCloseTo(0.60, 4);
    });

    // Leaving and returning to the deal view does not fire another preset pass-through.
    const pushesAfterEdit = pushPayloads.length;
    fireEvent.click(screen.getByText('Portfolio Exposure View'));
    fireEvent.click(screen.getByText('Deal Exposure & Layer Calc'));
    await screen.findByRole('button', { name: 'Deterministic Layer Calc' });
    expect(pushPayloads).toHaveLength(pushesAfterEdit);
  });

  it('scopes Deal sidebar to active programme (hiding other programmes), exposes Industry layer, and connects breadcrumb & overlays', async () => {
    const pushPayloads: any[] = [];
    const navCalls: string[] = [];
    const structCalls: string[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/exposure/presets')) {
        return new Response(
          JSON.stringify([
            {
              presetId: 'preset-ian-2022',
              name: 'Hurricane Ian (Cat 4 FL Landfall)',
              category: 'Cat 4 Hurricane',
              peril: 'WS',
              regionPerils: ['US-FL-WS'],
              windMph: 150,
              defaultDamageRatio: 0.042,
              exposedFraction: 0.45,
              description: 'FL Wind',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/programmes/prog-fl')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-fl',
            exposureEclipseProgrammeId: 'ee-prog-fl',
            cedentId: 'ced-fl',
            cedentName: 'Florida Mutual',
            programmeName: 'FL Wind XL',
            treatyYear: 2027,
            office: 'BDA',
            status: 'BOUND',
            structure: 'OCC_XL',
            currency: 'USD',
            serverName: 'BERMUDA-SQL01',
            edmDatabaseName: 'EDM_FL_2027',
            ertStatus: 'ERT_READY',
            totalTivM: 10000,
            priorTivM: 9200,
            yoyTivChangePct: 8.7,
            locationCount: 25000,
            limitM: 50,
            attachmentM: 80,
            signedLine: 1,
            regionPerils: ['US-FL-WS'],
            perils: ['WS'],
            granularTivM: { 'US-FL-WS': 10000 },
            segmentTivM: { RESIDENTIAL: 6000, COMMERCIAL: 4000 },
            linkedEdmDatabaseName: null,
            linkedViaCatModelJob: null,
            geographies: [],
            constructionMix: { Wood: 4200 },
            distanceToCoastMix: { 'a=> At the Coast': 5000 },
            layers: [{ layerId: 'l1', layerCode: 'L1', layerType: 'OCC_XL', name: '1st FL XL', attachmentM: 80, limitM: 50, signedLine: 1 }],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/industry')) {
        return new Response(
          JSON.stringify({
            datasetId: 'ds-industry-ws',
            cedentId: 'ced-industry',
            cedentName: 'Industry (US Windstorm)',
            currency: 'USD',
            source: 'USWS',
            segment: 'BUNDLED',
            countyCount: 1276,
            totalTivM: 67011181,
            segmentTotalsM: { BUNDLED: 67011181, RESIDENTIAL: 32019108, COMMERCIAL: 32905391, AUTO: 2086680 },
            note: 'Industry book',
            mapFeatures: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/overlays/hurricanes')) {
        return new Response(
          JSON.stringify({
            count: 1,
            source: 'NOAA HURDAT2',
            storms: [
              {
                stormId: 'AL092022',
                name: 'IAN',
                year: 2022,
                landfallState: 'FL',
                landfallCategory: 4,
                peakWindKt: 140,
                peakWindMph: 161.1,
                presetId: 'preset-ian-2022',
                regionPerils: ['US-FL-WS'],
                track: [{ lat: 26.67, lon: -82.22, windKt: 130, windMph: 149.6, category: 4 }],
                windSwaths: { type: 'FeatureCollection', features: [] },
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/push-through-layers')) {
        const body = JSON.parse(String(init?.body ?? '{}'));
        pushPayloads.push(body);
        return new Response(
          JSON.stringify({
            programmeId: body.programmeId,
            cedentName: 'Florida Mutual',
            programmeName: 'FL Wind XL',
            exposureEclipseProgrammeId: 'ee-prog-fl',
            currency: 'USD',
            mode: body.mode,
            curveSetId: 'calibrated-20261020',
            curveSetLabel: 'Calibrated',
            regionPerilsEvaluated: ['US-FL-WS'],
            totalTivM: 10000,
            exposedTivM: 4500,
            exposedFraction: body.exposedFraction,
            effectiveDamageRatio: 0.04,
            groundUpLossM: 180,
            lossBandM: { mean: 180, p10: 70, p50: 140, p90: 360 },
            tivBySegmentM: {},
            tivByRegionPerilM: {},
            scenarios: [
              {
                label: 'Hurricane IAN',
                tivM: 4500,
                damageRatio: 0.04,
                groundUpLossM: 180,
                totalCededM: 50,
                cedentNetLossM: 130,
                layers: [
                  {
                    layerId: 'l1',
                    layerCode: 'L1',
                    layerType: 'OCC_XL',
                    name: '1st FL XL',
                    deductibleM: 80,
                    limitM: 50,
                    share: 1,
                    lossToLayerM: 50,
                    cededLossM: 50,
                    exhausted: true,
                  },
                ],
              },
            ],
            payoutSweep: [],
            deterministicTrace: null,
            notes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 404 });
    });

    const progs = [
      { programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' },
      { programmeId: 'prog-other', cedentName: 'Hidden Other Cedent', programmeName: 'Other Treaty', treatyYear: 2027, status: 'QUOTED' },
    ] as unknown as ProgrammeDeal[];

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench
          programmes={progs}
          selectedProgId="prog-fl"
          onSelectProgramme={() => {}}
          onNavigateTab={(t) => navCalls.push(t)}
          onOpenStructure={(id) => structCalls.push(id)}
        />
      </QueryClientProvider>,
    );

    // Left sidebar shows active programme and does NOT list other programmes
    const sidebar = await screen.findByTestId('ee-left-sidebar');
    await waitFor(() => {
      expect(sidebar.textContent).toContain('Florida Mutual');
    });
    window.innerWidth = 1440;
    fireEvent.keyDown(screen.getByTestId('ee-pane-divider-left'), { key: 'ArrowRight' });
    expect((sidebar as HTMLElement).style.width).toBe('316px');
    expect(sidebar.textContent).not.toContain('Hidden Other Cedent');

    // Industry card is clickable even when scoped to a single programme
    fireEvent.click(screen.getByTestId('ee-industry-card'));
    await waitFor(() => {
      expect(screen.getByText(/Viewing Industry Layer/)).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId('ee-industry-card'));

    // Enable Hurricanes, pick Hurricane Ian -> floating PerilVista impact panel -> push through layers
    fireEvent.click(screen.getByRole('button', { name: 'Hurricanes' }));
    const stormSelect = await screen.findByLabelText('Select hurricane wind field');
    await waitFor(() => expect(stormSelect.textContent).toContain('IAN'));
    fireEvent.change(stormSelect, { target: { value: 'AL092022' } });
    // Breadcrumb & Open Structure button preserve programme context
    fireEvent.click(screen.getByRole('button', { name: 'Structuring Studio' }));
    expect(navCalls).toContain('dag');
    fireEvent.click(screen.getByRole('button', { name: 'Open Structure →' }));
    expect(structCalls).toContain('prog-fl');
  });

  it('Bugbot #1: shows $0 / No geographic overlap and disables push when hurricane, wildfire, or flood does not intersect the programme', async () => {
    const pushPayloads: any[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/exposure/presets')) {
        return new Response(
          JSON.stringify([
            {
              presetId: 'preset-ca-eq-m72',
              name: 'CA EQ',
              category: 'M7.2 Earthquake',
              peril: 'EQ',
              regionPerils: ['US-CA-EQ'],
              windMph: null,
              defaultDamageRatio: 0.035,
              exposedFraction: 0.42,
              description: 'CA EQ',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/programmes/prog-ca')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-ca',
            exposureEclipseProgrammeId: 'ee-prog-ca',
            cedentId: 'ced-ca',
            cedentName: 'Golden Gate EQ',
            programmeName: 'CA EQ Tower',
            treatyYear: 2027,
            office: 'BDA',
            status: 'BOUND',
            structure: 'OCC_XL',
            currency: 'USD',
            serverName: 'BERMUDA-SQL01',
            edmDatabaseName: 'EDM_PACIFIC_EQ_2027',
            ertStatus: 'ERT_READY',
            totalTivM: 12000,
            priorTivM: null,
            yoyTivChangePct: null,
            locationCount: 30000,
            limitM: 60,
            attachmentM: 100,
            signedLine: 1,
            regionPerils: ['US-CA-EQ'],
            perils: ['EQ'],
            granularTivM: { 'US-CA-EQ': 12000 },
            segmentTivM: { RESIDENTIAL: 7000, COMMERCIAL: 5000 },
            linkedEdmDatabaseName: null,
            linkedViaCatModelJob: null,
            geographies: [
              {
                geographyId: 'US-CA-06037',
                name: 'Los Angeles, CA',
                country: 'US',
                region: 'US-CA',
                lat: 34.05,
                lon: -118.24,
                regionPeril: 'US-CA-EQ',
                peril: 'EQ',
                tivM: 12000,
                buildingM: 7200,
                contentsM: 3600,
                biM: 1200,
                locationCount: 30000,
                coastalBand: 'e=> 2.0 - 5 Miles from Coast',
              },
            ],
            constructionMix: {},
            distanceToCoastMix: {},
            layers: [{ layerId: 'l-ca', layerCode: 'L1', layerType: 'OCC_XL', name: '1st CA EQ XL', attachmentM: 100, limitM: 60, signedLine: 1 }],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/overlays/hurricanes')) {
        return new Response(
          JSON.stringify({
            count: 1,
            source: 'NOAA HURDAT2',
            storms: [
              {
                stormId: 'AL092022',
                name: 'IAN',
                year: 2022,
                landfallState: 'FL',
                landfallCategory: 4,
                peakWindKt: 140,
                peakWindMph: 161.1,
                presetId: 'preset-ian-2022',
                regionPerils: ['US-FL-WS'],
                track: [{ lat: 26.67, lon: -82.22, windKt: 130, windMph: 149.6, category: 4 }],
                windSwaths: {
                  type: 'FeatureCollection',
                  features: [
                    {
                      type: 'Feature',
                      properties: { bandKt: 64 },
                      geometry: {
                        type: 'Polygon',
                        coordinates: [[[-83, 25], [-80, 25], [-80, 28], [-83, 28], [-83, 25]]],
                      },
                    },
                  ],
                },
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/hurricanes/impact')) {
        return new Response(
          JSON.stringify({
            stormId: 'AL092022',
            stormName: 'IAN',
            year: 2022,
            synthetic: false,
            scope: 'deal',
            programmeId: 'prog-ca',
            programmeCount: 1,
            currency: 'USD',
            panelBand: { lowFactor: 0.6, highFactor: 1.8 },
            reconRmaxShare: 1,
            footprint: [],
            geojson: { type: 'FeatureCollection', features: [] },
            summary: {
              countiesImpacted: 1,
              countiesWithTiv: 0,
              peakWindKt: 130,
              peakWindMph: 149.6,
              scopeTivM: 12000,
              tivInFieldM: 0,
              exposedFraction: 0,
              residentialTivM: 0,
              commercialTivM: 0,
              autoTivM: 0,
            },
            counties: [],
            tivBasis: '',
            notes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/overlays/flood')) {
        return new Response(
          JSON.stringify({
            live: false,
            minSeverity: 'Minor',
            source: 'NWS',
            counts: { alerts: 1 },
            notes: [],
            alerts: {
              type: 'FeatureCollection',
              features: [
                {
                  type: 'Feature',
                  properties: { event: 'Flood Warning', severity: 'Severe', state: 'FL' },
                  geometry: {
                    type: 'Polygon',
                    coordinates: [[[-81, 25], [-79, 25], [-79, 27], [-81, 27], [-81, 25]]],
                  },
                },
              ],
            },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/push-through-layers')) {
        pushPayloads.push(JSON.parse(String(init?.body ?? '{}')));
        return new Response(
          JSON.stringify({
            programmeId: 'prog-ca',
            cedentName: 'Golden Gate EQ',
            programmeName: 'CA EQ Tower',
            exposureEclipseProgrammeId: 'ee-prog-ca',
            currency: 'USD',
            mode: 'PRESET',
            curveSetId: 'calibrated-20261020',
            curveSetLabel: 'Calibrated',
            regionPerilsEvaluated: ['US-CA-EQ'],
            totalTivM: 12000,
            exposedTivM: 5040,
            exposedFraction: 0.42,
            effectiveDamageRatio: 0.035,
            groundUpLossM: 176.4,
            lossBandM: { mean: 176.4, p10: 60, p50: 120, p90: 350 },
            tivBySegmentM: {},
            tivByRegionPerilM: {},
            scenarios: [],
            payoutSweep: [],
            deterministicTrace: null,
            notes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 404 });
    });

    const progs = [
      { programmeId: 'prog-ca', cedentName: 'Golden Gate EQ', programmeName: 'CA EQ Tower', treatyYear: 2027, status: 'BOUND' },
    ] as unknown as ProgrammeDeal[];

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench programmes={progs} selectedProgId="prog-ca" onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('ee-active-programme-card').textContent).toContain('Golden Gate EQ');
    });

    // Enable FL Hurricane Ian on a CA-only programme -> floating impact panel reports $0.0m & disables push
    fireEvent.click(screen.getByRole('button', { name: 'Hurricanes' }));
    const stormSelect = await screen.findByLabelText('Select hurricane wind field');
    await waitFor(() => expect(stormSelect.textContent).toContain('IAN'));
    fireEvent.change(stormSelect, { target: { value: 'AL092022' } });
    const impactPanel = await screen.findByTestId('ee-hurricane-impact-panel');
    expect(impactPanel.textContent).toContain('$0.0m');
    const noOverlapBtn = screen.getByTestId('ee-impact-action-btn') as HTMLButtonElement;
    expect(noOverlapBtn.disabled).toBe(true);
    expect(noOverlapBtn.textContent).toContain('No Geographic Overlap');

    // Disable Hurricanes, enable FL Flood -> also must report $0 / No geographic overlap
    fireEvent.click(screen.getByRole('button', { name: 'Hurricanes' }));
    fireEvent.click(screen.getByRole('button', { name: 'Flood (live)' }));
    await waitFor(() => {
      const bar = screen.getByTestId('ee-overlay-impact-bar');
      expect(bar.textContent).toContain('Flood Alert Footprint');
      expect(bar.textContent).toContain('No geographic overlap');
    });
    expect(pushPayloads.some((p) => p.mode === 'WIND_CURVE' || p.mode === 'DAMAGE_RATIO')).toBe(false);
  });
});

describe('Bugbot #2 & #3 helpers', () => {
  it('Bugbot #2: resolves real programme EDM database name from catalog, prior jobs, or canonical map', () => {
    expect(
      resolveEdmDatabaseName(
        'prog-syn-001',
        [{ programmeId: 'prog-syn-001', edmDatabaseName: 'Re_BDA_27_BAYSHORE_WS_EDM_01' }],
        [],
      ),
    ).toBe('Re_BDA_27_BAYSHORE_WS_EDM_01');
    expect(
      resolveEdmDatabaseName(
        'prog-custom',
        [],
        [{ programmeId: 'prog-custom', edmDatabaseName: 'EDM_PRIOR_RUN_01' }],
      ),
    ).toBe('EDM_PRIOR_RUN_01');
    expect(resolveEdmDatabaseName('prog-farmers-us-27', [], [])).toBe('EDM_FARMERS_2027_Q1');
    expect(resolveEdmDatabaseName('prog-unknown-99', [], [])).toBe('');
  });

  it('Bugbot #3: pinned map grain spans full zoom range and matches active hover/click layer', () => {
    const pinnedState = resolveChoroplethLayerConfig('state', 'fill');
    expect(pinnedState.stateZoomRange).toEqual([0, 22]);
    expect(pinnedState.stateFillVis).toBe('visible');
    expect(pinnedState.countyFillVis).toBe('none');
    expect(resolveActiveChoroplethLayer('state', 'fill')).toBe('state-fill');

    const pinnedCountyBars = resolveChoroplethLayerConfig('county', 'bars');
    expect(pinnedCountyBars.countyZoomRange).toEqual([0, 22]);
    expect(pinnedCountyBars.countyBarsVis).toBe('visible');
    expect(pinnedCountyBars.stateBarsVis).toBe('none');
    expect(resolveActiveChoroplethLayer('county', 'bars')).toBe('county-bars');
  });
});

describe('Exposure Eclipse parity & filter-node deterministic push UI', () => {
  it('supports Wind Field Generator, Hurricane Hunters (Recon), editable loss-type tags, and Filtered Out layer status', async () => {
    const pushPayloads: any[] = [];
    let windGenCalled = false;
    let reconCalled = false;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/exposure/presets')) {
        return new Response(
          JSON.stringify([
            {
              presetId: 'preset-ian-2022',
              name: 'Hurricane Ian (Cat 4 FL Landfall)',
              category: 'Cat 4 Hurricane',
              peril: 'WS',
              regionPerils: ['US-FL-WS'],
              windMph: 150,
              defaultDamageRatio: 0.042,
              exposedFraction: 0.45,
              description: 'FL Wind',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/programmes/prog-fl')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-fl',
            exposureEclipseProgrammeId: 'ee-prog-fl',
            cedentId: 'ced-fl',
            cedentName: 'Florida Mutual',
            programmeName: 'FL Wind XL',
            treatyYear: 2027,
            office: 'BDA',
            status: 'BOUND',
            structure: 'OCC_XL',
            currency: 'USD',
            serverName: 'BERMUDA-SQL01',
            edmDatabaseName: 'EDM_FL_2027',
            ertStatus: 'ERT_READY',
            totalTivM: 10000,
            priorTivM: null,
            yoyTivChangePct: null,
            locationCount: 25000,
            limitM: 50,
            attachmentM: 80,
            signedLine: 1,
            regionPerils: ['US-FL-WS'],
            perils: ['WS'],
            granularTivM: { 'US-FL-WS': 10000 },
            segmentTivM: { RESIDENTIAL: 6000, COMMERCIAL: 4000 },
            linkedEdmDatabaseName: null,
            linkedViaCatModelJob: null,
            geographies: [
              {
                geographyId: 'US-FL-12086',
                name: 'Miami-Dade, FL',
                country: 'US',
                region: 'US-FL',
                lat: 25.76,
                lon: -80.19,
                regionPeril: 'US-FL-WS',
                peril: 'WS',
                tivM: 10000,
                buildingM: 6000,
                contentsM: 3000,
                biM: 1000,
                locationCount: 25000,
                coastalBand: 'a=> At the Coast',
              },
            ],
            constructionMix: {},
            distanceToCoastMix: {},
            layers: [{ layerId: 'l1', layerCode: 'L1', layerType: 'OCC_XL', name: '1st FL XL', attachmentM: 80, limitM: 50, signedLine: 1 }],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/overlays/wind-field/generate')) {
        windGenCalled = true;
        return new Response(
          JSON.stringify({
            stormId: 'SYN-257801-130',
            name: 'MIAMI CAT 4',
            year: 2027,
            synthetic: true,
            landfallState: 'FL',
            landfallCategory: 4,
            peakWindKt: 130,
            peakWindMph: 149.6,
            presetId: 'preset-ian-2022',
            regionPerils: ['US-FL-WS'],
            track: [{ lat: 25.76, lon: -80.19, windKt: 130, windMph: 149.6, category: 4 }],
            windSwaths: { type: 'FeatureCollection', features: [] },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/overlays/hurricanes')) {
        return new Response(
          JSON.stringify({ count: 0, storms: [], source: 'NOAA HURDAT2' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/overlays/recon')) {
        reconCalled = true;
        return new Response(
          JSON.stringify({
            live: false,
            mode: 'replay',
            source: 'NHC Recon Replay Mission',
            aircraft: [
              {
                aircraft: 'AF302',
                aircraftType: 'USAF WC-130J',
                missionId: '1814A',
                stormName: 'MILTON (REPLAY)',
                lat: 26.35,
                lon: -83.28,
                headingDeg: 45,
                latestSurfaceKt: 128,
                latestSurfaceMph: 147.3,
                peakSurfaceKt: 134,
                peakSurfaceMph: 154.2,
                fixCount: 8,
                observedAt: '2024-10-09T14:46:00Z',
              },
            ],
            fixes: [],
            tracks: { type: 'FeatureCollection', features: [] },
            vortexFixes: [],
            counts: { aircraft: 1, fixes: 8, vortexFixes: 1, activeStorms: 0 },
            notes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/push-through-layers')) {
        const body = JSON.parse(String(init?.body ?? '{}'));
        pushPayloads.push(body);
        const isFiltered = body.eventPeril === 'EQ';
        return new Response(
          JSON.stringify({
            programmeId: 'prog-fl',
            cedentName: 'Florida Mutual',
            programmeName: 'FL Wind XL',
            exposureEclipseProgrammeId: 'ee-prog-fl',
            currency: 'USD',
            mode: body.mode,
            curveSetId: 'calibrated-20261020',
            curveSetLabel: 'Calibrated',
            regionPerilsEvaluated: ['US-FL-WS'],
            eventPeril: body.eventPeril,
            eventRegions: body.eventRegions ?? [],
            filteredOutLayerCount: isFiltered ? 1 : 0,
            totalTivM: 10000,
            exposedTivM: 4500,
            exposedFraction: body.exposedFraction,
            effectiveDamageRatio: 0.04,
            groundUpLossM: 180,
            lossBandM: { mean: 180, p10: 70, p50: 140, p90: 360 },
            tivBySegmentM: {},
            tivByRegionPerilM: {},
            scenarios: [
              {
                label: body.eventName || 'Scenario',
                tivM: 4500,
                damageRatio: 0.04,
                groundUpLossM: 180,
                totalCededM: isFiltered ? 0 : 50,
                cedentNetLossM: isFiltered ? 180 : 130,
                layers: [
                  {
                    layerId: 'l1',
                    layerCode: 'L1',
                    layerType: 'OCC_XL',
                    name: '1st FL XL',
                    deductibleM: 80,
                    limitM: 50,
                    share: 1,
                    lossToLayerM: isFiltered ? 0 : 50,
                    cededLossM: isFiltered ? 0 : 50,
                    exhausted: !isFiltered,
                    filteredOut: isFiltered,
                    filterReason: isFiltered ? "Filtered out by 'Filter: FL Wind' (allows US-FL-WS; event is US-CA-EQ)" : null,
                  },
                ],
              },
            ],
            payoutSweep: [],
            deterministicTrace: null,
            notes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 404 });
    });

    const progs = [
      { programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' },
    ] as unknown as ProgrammeDeal[];

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench programmes={progs} selectedProgId="prog-fl" onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    // 1. Open floating Live Storm panel -> toggle Hurricane Hunters & Custom Wind Field generator
    fireEvent.click(screen.getByTestId('ee-live-storm-toggle'));
    expect(await screen.findByTestId('ee-live-storm-panel')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Hurricane hunters' }));
    await waitFor(() => {
      expect(reconCalled).toBe(true);
      expect(screen.getByTestId('ee-recon-status-bar').textContent).toContain('AF302');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Custom wind field' }));
    expect(screen.getByTestId('ee-wind-field-generator')).toBeTruthy();
    const stormName = screen.getByLabelText('Synthetic storm name') as HTMLInputElement;
    expect(stormName.value).toBe('');
    fireEvent.change(stormName, { target: { value: 'MIAMI CAT 4' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate Wind Field' }));
    await waitFor(() => {
      expect(windGenCalled).toBe(true);
    });

    // 2. Open Deterministic Layer Calc drawer, edit Loss Type tag to EQ / US-CA, and push -> Filtered Out
    fireEvent.click(screen.getByRole('button', { name: 'Deterministic Layer Calc' }));
    fireEvent.change(screen.getByTestId('ee-event-peril-select'), { target: { value: 'EQ' } });
    fireEvent.change(screen.getByTestId('ee-event-region-select'), { target: { value: 'US-CA' } });
    fireEvent.click(screen.getByTestId('ee-push-layers-btn'));

    await waitFor(() => {
      expect(pushPayloads.some((p) => p.eventPeril === 'EQ' && p.eventRegions?.includes('US-CA'))).toBe(true);
      expect(screen.getByTestId('ee-layer-impact-table').textContent).toContain('Filtered Out');
    });
  });

  it('runs Portfolio Book Stress Test & Backtest and slices by Programmes, Counties, States, and Offices (and embeds cleanly in Kraken)', async () => {
    const stressPayloads: any[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/exposure/portfolio/stress-test')) {
        stressPayloads.push(JSON.parse(String(init?.body ?? '{}')));
        return new Response(
          JSON.stringify({
            currency: 'USD',
            eventKind: 'HURRICANE',
            eventName: 'Hurricane IAN (2022)',
            eventPeril: 'WS',
            eventRegions: ['US-FL'],
            eventRegionPerils: ['US-FL-WS'],
            curveSetId: 'calibrated-20261020',
            summary: {
              programmesEvaluated: 34,
              programmesImpacted: 6,
              programmesFilteredOut: 4,
              programmesNoOverlap: 24,
              layersAttached: 8,
              layersExhausted: 2,
              layersFilteredOut: 12,
              totalBookTivM: 250000,
              exposedTivM: 48000,
              totalGroundUpLossM: 640,
              grossCededLossM: 125.5,
              retroRecoveryM: 25.5,
              netBookLossM: 100.0,
              lossBandM: { mean: 640, p10: 210, p50: 480, p90: 1280 },
            },
            byCounty: [
              {
                geographyId: 'US-FL-12086',
                name: 'Miami-Dade, FL',
                state: 'FL',
                region: 'US-FL',
                lat: 25.76,
                lon: -80.19,
                peakWindMph: 142.5,
                exposedTivM: 22000,
                groundUpLossM: 410,
                attributedCededLossM: 82.0,
                shareOfLossPct: 64.1,
                programmeCount: 6,
                cedents: ['Farmers Group'],
              },
            ],
            byState: [
              {
                state: 'FL',
                region: 'US-FL',
                peakWindMph: 142.5,
                exposedTivM: 48000,
                groundUpLossM: 640,
                attributedCededLossM: 100.0,
                shareOfLossPct: 100.0,
                countyCount: 5,
                programmeCount: 6,
              },
            ],
            byOffice: [
              {
                key: 'BDA',
                programmeCount: 20,
                impactedCount: 6,
                exposedTivM: 48000,
                groundUpLossM: 640,
                grossCededLossM: 125.5,
                retroRecoveryM: 25.5,
                netBookLossM: 100.0,
              },
            ],
            byCedent: [],
            byStatus: [],
            byStructure: [],
            programmes: [
              {
                programmeId: 'prog-fl',
                cedentName: 'Florida Mutual',
                programmeName: 'FL Wind XL',
                treatyYear: 2027,
                office: 'BDA',
                status: 'BOUND',
                direction: 'ASSUMED',
                structure: 'OCC_XL',
                currency: 'USD',
                totalTivM: 10000,
                exposedTivM: 8000,
                peakWindMph: 142.5,
                groundUpLossM: 220,
                cededLossM: 50,
                impactStatus: 'EXHAUSTED',
                layersTotal: 1,
                layersAttached: 1,
                layersExhausted: 1,
                layersFilteredOut: 0,
                topCounty: 'Miami-Dade, FL',
              },
            ],
            notes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/portfolio')) {
        return new Response(
          JSON.stringify({
            currency: 'USD',
            programmeCount: 34,
            cedentCount: 20,
            totalTivM: 250000,
            totalLocations: 500000,
            byRegionPerilM: {},
            byPerilM: {},
            bySegmentM: {},
            mapFeatures: [],
            clients: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/presets')) {
        return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
    });

    const progs = [
      { programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' },
    ] as unknown as ProgrammeDeal[];

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench
          embedded
          initialSubView="portfolio"
          programmes={progs}
          selectedProgId="prog-fl"
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    // Embedded mode omits standalone app header so it feels native inside Kraken
    expect(screen.getByTestId('exposure-eclipse-workspace').className).toContain('ee-embedded');
    expect(screen.queryByRole('banner')).toBeNull();

    // Open Book Stress Test & Backtest tab and run
    fireEvent.click(screen.getByRole('button', { name: /Book Stress Test & Backtest/ }));
    fireEvent.click(screen.getByTestId('ee-run-book-stress-btn'));

    await waitFor(() => {
      expect(stressPayloads.length).toBe(1);
      expect(screen.getByTestId('ee-portfolio-stress-kpis').textContent).toContain('$100.00m');
      expect(screen.getByTestId('ee-stress-programmes-table').textContent).toContain('Florida Mutual');
    });

    // Slice by Top Counties & States
    fireEvent.click(screen.getByRole('button', { name: /Top Counties/ }));
    expect(screen.getByTestId('ee-stress-counties-table').textContent).toContain('Miami-Dade, FL');

    fireEvent.click(screen.getByRole('button', { name: /States/ }));
    expect(screen.getByTestId('ee-stress-states-table').textContent).toContain('100.0%');

    fireEvent.click(screen.getByRole('button', { name: /Offices/ }));
    expect(screen.getByTestId('ee-stress-offices-table').textContent).toContain('BDA');
  });
});

describe('Exposure Eclipse county hurricane impact + sidebar swap', () => {
  it('prices county wind slices with editable SSHWS ratios, pushes county loss through layers, and offers a way back to the menu', async () => {
    window.localStorage.removeItem('kraken-sshws-assumptions');
    const pushPayloads: any[] = [];
    const impactPayloads: any[] = [];
    const backCalls: number[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const json = (body: unknown) =>
        new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
      if (url.includes('/api/exposure/presets')) return json([]);
      if (url.includes('/api/exposure/programmes/prog-fl')) {
        return json({
          programmeId: 'prog-fl', exposureEclipseProgrammeId: 'ee-prog-fl', cedentId: 'c', cedentName: 'Florida Mutual',
          programmeName: 'FL Wind XL', treatyYear: 2027, office: 'BDA', status: 'BOUND', structure: 'OCC_XL', currency: 'USD',
          serverName: 's', edmDatabaseName: 'e', ertStatus: 'ERT_READY', totalTivM: 1000, priorTivM: null, yoyTivChangePct: null,
          locationCount: 10, limitM: 50, attachmentM: 5, signedLine: 1, regionPerils: ['US-FL-WS'], perils: ['WS'],
          granularTivM: { 'US-FL-WS': 1000 }, segmentTivM: { RESIDENTIAL: 1000 }, linkedEdmDatabaseName: null,
          linkedViaCatModelJob: null, geographies: [], constructionMix: {}, distanceToCoastMix: {},
          layers: [{ layerId: 'l1', layerCode: 'L1', layerType: 'OCC_XL', name: '1st FL XL', attachmentM: 5, limitM: 50, signedLine: 1 }],
        });
      }
      if (url.includes('/api/exposure/overlays/hurricanes')) {
        return json({
          count: 1, source: 'NOAA HURDAT2',
          storms: [{
            stormId: 'AL092022', name: 'IAN', year: 2022, landfallState: 'FL', landfallCategory: 4, peakWindKt: 140,
            peakWindMph: 161.1, presetId: 'preset-ian-2022', regionPerils: ['US-FL-WS'],
            track: [{ lat: 26.7, lon: -82.2, windKt: 130, windMph: 149.6, category: 4 }],
            windSwaths: { type: 'FeatureCollection', features: [] },
          }],
        });
      }
      if (url.includes('/api/exposure/hurricanes/impact')) {
        impactPayloads.push(JSON.parse(String(init?.body ?? '{}')));
        return json({
          stormId: 'AL092022', stormName: 'IAN', year: 2022, synthetic: false, scope: 'deal', programmeId: 'prog-fl',
          programmeCount: 1, currency: 'USD', panelBand: { lowFactor: 0.596, highFactor: 1.862 }, reconRmaxShare: 1,
          footprint: [], geojson: { type: 'FeatureCollection', features: [] },
          summary: { countiesImpacted: 2, countiesWithTiv: 1, peakWindKt: 135, peakWindMph: 155.4, scopeTivM: 1000,
            tivInFieldM: 100, exposedFraction: 0.1, residentialTivM: 100, commercialTivM: 0, autoTivM: 0 },
          counties: [
            { geoid: '12071', geographyId: 'US-FL-12071', name: 'Lee', state: 'FL', lat: 26.6, lon: -81.8, maxWindKt: 135,
              maxWindMph: 155.4, maxCategory: 4, closestDistanceNm: 5, rmaxAtClosestNm: 15, rmaxSource: 'willoughby',
              windBands: [{ category: 1, areaFraction: 0.5, maxWindKt: 80 }, { category: 4, areaFraction: 0.5, maxWindKt: 135 }],
              speedBins: [], hasTiv: true, tivM: 100, residentialTivM: 100, commercialTivM: 0, autoTivM: 0,
              pcsLossM: 6, customLossM: 7.8, programmeCount: 1,
              byProgramme: [{ programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', tivM: 100, lossMeanM: 7.8 }], },
            { geoid: '12015', geographyId: 'US-FL-12015', name: 'Charlotte', state: 'FL', lat: 26.9, lon: -82.0, maxWindKt: 133,
              maxWindMph: 153, maxCategory: 4, closestDistanceNm: 8, rmaxAtClosestNm: 15, rmaxSource: 'willoughby',
              windBands: [{ category: 4, areaFraction: 1, maxWindKt: 133 }], speedBins: [], hasTiv: false, tivM: 0,
              residentialTivM: 0, commercialTivM: 0, autoTivM: 0, pcsLossM: 0, customLossM: 0, programmeCount: 0, byProgramme: [] },
          ],
          tivBasis: 'County TIV allocation note', notes: [],
        });
      }
      if (url.includes('/api/exposure/push-through-layers')) {
        const body = JSON.parse(String(init?.body ?? '{}'));
        pushPayloads.push(body);
        return json({
          programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', exposureEclipseProgrammeId: 'ee-prog-fl',
          currency: 'USD', mode: body.mode, curveSetId: 'c', curveSetLabel: 'c', regionPerilsEvaluated: ['US-FL-WS'],
          totalTivM: 1000, exposedTivM: 100, exposedFraction: body.exposedFraction ?? 0.1, effectiveDamageRatio: 0.078,
          groundUpLossM: body.grossLossM ?? 0, lossBandM: { mean: 0, p10: 0, p50: 0, p90: 0 }, tivBySegmentM: {},
          tivByRegionPerilM: {}, scenarios: [], payoutSweep: [], deterministicTrace: null, notes: [],
        });
      }
      return new Response('{}', { status: 404 });
    });

    const progs = [{ programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' }] as unknown as ProgrammeDeal[];
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench embedded programmes={progs} selectedProgId="prog-fl" onSelectProgramme={() => {}} onBackToMenu={() => backCalls.push(1)} />
      </QueryClientProvider>,
    );

    // The Exposure rail replaces the Kraken menu and offers a way back
    fireEvent.click(await screen.findByTestId('ee-back-to-menu'));
    expect(backCalls.length).toBe(1);

    fireEvent.click(screen.getByRole('button', { name: 'Hurricanes' }));
    const stormSelect = await screen.findByLabelText('Select hurricane wind field');
    await waitFor(() => expect(stormSelect.textContent).toContain('IAN'));
    fireEvent.change(stormSelect, { target: { value: 'AL092022' } });
    const panel = await screen.findByTestId('ee-hurricane-impact-panel');
    await waitFor(() => expect(impactPayloads.some((p) => p.stormId === 'AL092022' && p.programmeId === 'prog-fl')).toBe(true));
    // Lee: 100 x (0.5 x 1.4% + 0.5 x 14.2%) = $7.8m; Charlotte has no TIV
    await waitFor(() => expect(screen.getByTestId('ee-impact-loss-mean').textContent).toContain('7.8'));
    expect(screen.getByTestId('ee-impact-county-table').textContent).toContain('Charlotte');

    // Clicking a county row expands its client/programme exposure & loss breakdown
    fireEvent.click(screen.getByTestId('ee-impact-county-row-12071'));
    expect(await screen.findByTestId('ee-impact-county-clients-12071')).toBeTruthy();
    expect(screen.getByTestId('ee-impact-county-clients-12071').textContent).toContain('Florida Mutual');

    // Dock floating panel to right-hand Detail rail and pop back to map
    fireEvent.click(screen.getByRole('button', { name: '→ detail' }));
    expect(screen.getByRole('button', { name: '↩ map' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '↩ map' }));
    expect(screen.getByRole('button', { name: '→ detail' })).toBeTruthy();

    // Editing the Cat 4 ratio reprices instantly: 100 x (0.5 x 1.4% + 0.5 x 20%) = $10.7m
    fireEvent.click(screen.getByRole('button', { name: 'Edit ratios' }));
    fireEvent.change(screen.getByLabelText('Cat 4 mean'), { target: { value: '20' } });
    await waitFor(() => expect(screen.getByTestId('ee-impact-loss-mean').textContent).toContain('10.7'));

    // County exposure override scales that county's loss
    fireEvent.change(screen.getByLabelText('Lee exposed %'), { target: { value: '50' } });
    await waitFor(() => expect(screen.getByTestId('ee-impact-loss-mean').textContent).toContain('5.4'));

    // Push the county loss through the programme's layers as the event ground-up loss
    fireEvent.click(screen.getByTestId('ee-impact-action-btn'));
    await waitFor(() => {
      const last = pushPayloads.at(-1);
      expect(last?.mode).toBe('DIRECT_LOSS');
      expect(last?.grossLossM).toBeCloseTo(5.35, 2);
      expect(last?.eventPeril).toBe('WS');
      expect(last?.eventRegions).toEqual(['US-FL']);
    });
    expect(panel).toBeTruthy();
    window.localStorage.removeItem('kraken-sshws-assumptions');
  });

  it('recomputes construction, coast, age, occupancy, and stories for each clicked geography in Deal View', async () => {
    const json = (data: unknown) =>
      new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } });

    const geoCalls: string[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/exposure/presets')) return json([]);
      if (url.includes('/api/exposure/programmes/prog-multi/geography/US-FL-12086')) {
        geoCalls.push('US-FL-12086');
        return json({
          programmeId: 'prog-multi',
          geographyId: 'US-FL-12086',
          name: 'Miami-Dade, FL',
          level: 'county',
          currency: 'USD',
          totalTivM: 210,
          locationCount: 583,
          shareOfScopePct: 21.0,
          industryTivM: 420000,
          clientMarketSharePct: 0.05,
          perils: ['WS'],
          byConstructionM: { Masonry: 92, 'Reinforced Concrete': 64, Wood: 34, Steel: 20 },
          byCoastalBandM: { 'a=> At the Coast': 210 },
          byYearBuiltM: { '2010+': 80, '1995–2009': 70, '1970–1994': 40, 'Pre-1970': 20 },
          byOccupancyM: { COMMERCIAL: 115, RESIDENTIAL: 75, INDUSTRIAL: 15, AUTO: 5 },
          byStoriesM: { '4–7 Stories': 95, '8+ Stories': 65, '1–3 Stories': 50 },
        });
      }
      if (url.includes('/api/exposure/programmes/prog-multi/geography/US-TX-48201')) {
        geoCalls.push('US-TX-48201');
        return json({
          programmeId: 'prog-multi',
          geographyId: 'US-TX-48201',
          name: 'Harris, TX',
          level: 'county',
          currency: 'USD',
          totalTivM: 340,
          locationCount: 944,
          shareOfScopePct: 34.0,
          industryTivM: 510000,
          clientMarketSharePct: 0.067,
          perils: ['WS'],
          byConstructionM: { Wood: 185, Masonry: 82, 'Reinforced Concrete': 43, Steel: 30 },
          byCoastalBandM: { 'e=> 2.0 - 5 Miles from Coast': 340 },
          byYearBuiltM: { '1970–1994': 140, '1995–2009': 100, 'Pre-1970': 60, '2010+': 40 },
          byOccupancyM: { RESIDENTIAL: 210, COMMERCIAL: 90, INDUSTRIAL: 25, AUTO: 15 },
          byStoriesM: { '1–3 Stories': 245, '4–7 Stories': 65, '8+ Stories': 30 },
        });
      }
      if (url.includes('/api/exposure/programmes/prog-multi')) {
        return json({
          programmeId: 'prog-multi',
          exposureEclipseProgrammeId: 'ee-prog-multi',
          cedentId: 'ced-multi',
          cedentName: 'Multi-State Mutual',
          programmeName: 'US Wind Cat XL',
          treatyYear: 2027,
          office: 'BDA',
          status: 'BOUND',
          structure: 'OCC_XL',
          currency: 'USD',
          serverName: 'BERMUDA-SQL01',
          edmDatabaseName: 'EDM_MULTI_2027',
          ertStatus: 'ERT_READY',
          totalTivM: 1000,
          priorTivM: null,
          yoyTivChangePct: null,
          locationCount: 2777,
          limitM: 50,
          attachmentM: 80,
          signedLine: 1,
          regionPerils: ['US-FL-WS', 'US-TX-WS'],
          perils: ['WS'],
          granularTivM: { 'US-FL-WS': 500, 'US-TX-WS': 500 },
          segmentTivM: { RESIDENTIAL: 480, COMMERCIAL: 360, INDUSTRIAL: 110, AUTO: 50 },
          linkedEdmDatabaseName: null,
          linkedViaCatModelJob: null,
          geographies: [
            {
              geographyId: 'US-FL-12086',
              name: 'Miami-Dade, FL',
              country: 'US',
              region: 'US-FL',
              lat: 25.76,
              lon: -80.19,
              regionPeril: 'US-FL-WS',
              peril: 'WS',
              tivM: 210,
              buildingM: 126,
              contentsM: 63,
              biM: 21,
              locationCount: 583,
              coastalBand: 'a=> At the Coast',
            },
            {
              geographyId: 'US-TX-48201',
              name: 'Harris, TX',
              country: 'US',
              region: 'US-TX',
              lat: 29.76,
              lon: -95.37,
              regionPeril: 'US-TX-WS',
              peril: 'WS',
              tivM: 340,
              buildingM: 204,
              contentsM: 102,
              biM: 34,
              locationCount: 944,
              coastalBand: 'e=> 2.0 - 5 Miles from Coast',
            },
          ],
          constructionMix: { Wood: 420, Masonry: 290, 'Reinforced Concrete': 170, Steel: 120 },
          yearBuiltMix: { '1995–2009': 320, '1970–1994': 280, '2010+': 220, 'Pre-1970': 180 },
          storiesMix: { '1–3 Stories': 640, '4–7 Stories': 240, '8+ Stories': 120 },
          distanceToCoastMix: { 'a=> At the Coast': 500, 'e=> 2.0 - 5 Miles from Coast': 500 },
          layers: [{ layerId: 'l1', layerCode: 'L1', layerType: 'OCC_XL', name: '1st XL', attachmentM: 80, limitM: 50, signedLine: 1 }],
        });
      }
      return new Response('{}', { status: 404 });
    });

    const progs = [{ programmeId: 'prog-multi', cedentName: 'Multi-State Mutual', programmeName: 'US Wind Cat XL', treatyYear: 2027, status: 'BOUND' }] as unknown as ProgrammeDeal[];
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench embedded programmes={progs} selectedProgId="prog-multi" onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    // Click Miami-Dade, FL in the map table fallback
    fireEvent.click(await screen.findByText('Miami-Dade, FL'));
    await waitFor(() => expect(geoCalls).toContain('US-FL-12086'));
    await waitFor(() => expect(screen.getByTestId('ee-geo-mix-construction').textContent).toContain('$92m'));
    expect(screen.getByTestId('ee-geo-mix-construction').textContent).not.toContain('$420m');
    expect(screen.getByTestId('ee-geo-mix-coastal').textContent).toContain('a=> At the Coast');
    expect(screen.getByTestId('ee-geo-mix-coastal').textContent).toContain('$210m');
    expect(screen.getByTestId('ee-geo-mix-age').textContent).toContain('2010+');
    expect(screen.getByTestId('ee-geo-mix-age').textContent).toContain('$80m');
    expect(screen.getByTestId('ee-geo-mix-occupancy').textContent).toContain('COMMERCIAL');
    expect(screen.getByTestId('ee-geo-mix-occupancy').textContent).toContain('$115m');
    expect(screen.getByTestId('ee-geo-mix-stories').textContent).toContain('4–7 Stories');
    expect(screen.getByTestId('ee-geo-mix-stories').textContent).toContain('$95m');

    // Click Harris, TX and verify every mix recomputes to Harris's numbers
    fireEvent.click(screen.getByText('Harris, TX'));
    await waitFor(() => expect(geoCalls).toContain('US-TX-48201'));
    await waitFor(() => expect(screen.getByTestId('ee-geo-mix-construction').textContent).toContain('$185m'));
    expect(screen.getByTestId('ee-geo-mix-coastal').textContent).toContain('e=> 2.0 - 5 Miles from Coast');
    expect(screen.getByTestId('ee-geo-mix-coastal').textContent).toContain('$340m');
    expect(screen.getByTestId('ee-geo-mix-age').textContent).toContain('$140m');
    expect(screen.getByTestId('ee-geo-mix-occupancy').textContent).toContain('$210m');
    expect(screen.getByTestId('ee-geo-mix-stories').textContent).toContain('$245m');
  });
});

describe('Exposure workbench rollout', () => {
  it('keeps the map in the center, paints actions navy, and does not request a location table', async () => {
    const urls: string[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      urls.push(url);
      if (url.includes('/api/exposure/presets')) {
        return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      if (url.includes('/api/exposure/programmes/prog-fl')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-fl',
            exposureEclipseProgrammeId: 'ee-prog-fl',
            cedentId: 'ced-fl',
            cedentName: 'Florida Mutual',
            programmeName: 'FL Wind XL',
            treatyYear: 2027,
            office: 'BDA',
            status: 'BOUND',
            structure: 'OCC_XL',
            currency: 'USD',
            serverName: 'BERMUDA-SQL01',
            edmDatabaseName: 'EDM_FL_2027',
            ertStatus: 'ERT_READY',
            totalTivM: 10000,
            priorTivM: null,
            yoyTivChangePct: null,
            locationCount: 25000,
            limitM: 50,
            attachmentM: 80,
            signedLine: 1,
            regionPerils: ['US-FL-WS'],
            perils: ['WS'],
            granularTivM: { 'US-FL-WS': 10000 },
            segmentTivM: {},
            linkedEdmDatabaseName: null,
            linkedViaCatModelJob: null,
            geographies: [],
            constructionMix: {},
            distanceToCoastMix: {},
            layers: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench
          programmes={[{ programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' }] as never}
          selectedProgId="prog-fl"
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    const workspace = await screen.findByTestId('exposure-eclipse-workspace');
    expect(workspace.className).toContain('wb-scope');
    expect(workspace.className).toContain('ee-workspace');

    const map = document.querySelector('.ee-map-stage');
    expect(map).toBeTruthy();
    expect(map?.closest('.ee-center')).toBeTruthy();

    const primary = screen.getByRole('button', { name: 'Deal Exposure & Layer Calc' });
    expect(primary.className).toContain('ee-btn-primary');
    primary.focus();
    expect(document.activeElement).toBe(primary);

    await waitFor(() => expect(urls.some((url) => url.includes('/api/exposure/programmes/prog-fl'))).toBe(true));
    expect(urls.some((url) => /\/locations\b|location-table|location_rows/i.test(url))).toBe(false);
  });
});

describe('Exposure bottom panel resize', () => {
  const previousInnerHeight = window.innerHeight;
  afterEach(() => {
    window.innerHeight = previousInnerHeight;
  });

  it('drags the open panel, keeps that height across Hide, and scrolls both tabs inside it', async () => {
    window.innerHeight = 900;
    const saved: { key: string; value: unknown }[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (url.includes('/api/preferences/') && method === 'PUT') {
        const key = decodeURIComponent(url.split('/api/preferences/')[1] ?? '');
        const parsed = JSON.parse(String(init?.body ?? '{}')) as { value: unknown };
        saved.push({ key, value: parsed.value });
        return new Response(JSON.stringify({ prefKey: key, value: parsed.value }), { status: 200 });
      }
      if (url.includes('/api/preferences/')) {
        return new Response(JSON.stringify({ prefKey: 'exposure-drawer-height', value: null }), { status: 200 });
      }
      return new Response('{}', { status: 404 });
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench
          programmes={[{ programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' }] as unknown as ProgrammeDeal[]}
          selectedProgId="prog-fl"
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    const drawer = screen.getByTestId('ee-bottom-drawer');
    expect(drawer.className).toContain('collapsed');
    expect(screen.queryByTestId('ee-drawer-divider')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Show ▴' }));
    expect(drawer.style.height).toBe('320px');
    const handle = screen.getByTestId('ee-drawer-divider');
    expect(handle.getAttribute('aria-orientation')).toBe('horizontal');

    fireEvent.keyDown(handle, { key: 'ArrowUp' });
    expect(drawer.style.height).toBe('336px');

    const pointer = (type: string, clientY: number) => {
      const event = new MouseEvent(type, { button: 0, buttons: 1, clientY, bubbles: true, cancelable: true });
      Object.defineProperty(event, 'clientY', { value: clientY });
      return event;
    };
    handle.dispatchEvent(pointer('pointerdown', 400));
    expect(handle.classList.contains('is-dragging')).toBe(true);
    await act(async () => {
      handle.dispatchEvent(pointer('pointermove', 360));
    });
    handle.dispatchEvent(pointer('pointerup', 360));
    expect(handle.classList.contains('is-dragging')).toBe(false);
    expect(document.body.style.cursor).toBe('');
    expect(drawer.style.height).toBe('376px');

    fireEvent.click(screen.getByRole('button', { name: 'Deterministic Layer Calc' }));
    const body = screen.getByTestId('ee-drawer-body');
    expect(body.className).toContain('ee-drawer-body');
    expect(body.textContent).not.toContain('Group by:');
    fireEvent.click(screen.getByRole('button', { name: /Pivot & Exposure Table/ }));
    expect(body.contains(screen.getByText('Group by:'))).toBe(true);
    expect(body.textContent).toContain('Geography');
    expect(body.textContent).toContain('TIV ($M)');

    fireEvent.click(screen.getByRole('button', { name: 'Hide ▾' }));
    expect(drawer.className).toContain('collapsed');
    expect(drawer.style.height).toBe('');
    expect(screen.queryByTestId('ee-drawer-divider')).toBeNull();
    expect(screen.queryByTestId('ee-drawer-body')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Show ▴' }));
    expect(drawer.style.height).toBe('376px');
    expect(screen.getByTestId('ee-drawer-body').contains(screen.getByText('Group by:'))).toBe(true);

    await waitFor(() => {
      expect(saved.some((row) => row.key === 'exposure-drawer-height' && row.value === 376)).toBe(true);
    });
    expect(localStorage.getItem('exposure-drawer-height')).toBeNull();
    expect(sessionStorage.getItem('exposure-drawer-height')).toBeNull();
  });
});

describe('Exposure Eclipse custom shape footprint programme links', () => {
  it('opens a programme from the Custom Shape Footprint list', async () => {
    const opened: string[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const json = (body: unknown) =>
        new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
      if (url.includes('/api/exposure/presets')) return json([]);
      if (url.includes('/api/exposure/portfolio')) {
        return json({
          currency: 'USD',
          programmeCount: 1,
          cedentCount: 1,
          totalTivM: 1000,
          totalLocations: 10,
          byRegionPerilM: {},
          byPerilM: {},
          bySegmentM: {},
          mapFeatures: [],
          clients: [],
        });
      }
      if (url.includes('/api/exposure/drawn-shape-tiv')) {
        return json({
          currency: 'USD',
          peril: 'WS',
          totalTivM: 7,
          programmesImpacted: 1,
          countiesTouched: 1,
          statesTouched: ['FL'],
          locationSource: 'edm_parquet',
          byClient: [{ cedentName: 'Florida Mutual', tivM: 7, programmeCount: 1, programmeId: 'prog-fl' }],
          byProgramme: [{ programmeId: 'prog-fl', programmeName: 'FL Wind XL', cedentName: 'Florida Mutual', tivM: 7 }],
        });
      }
      if (url.includes('/api/exposure/programmes/prog-fl')) {
        return json({
          programmeId: 'prog-fl', exposureEclipseProgrammeId: 'ee-prog-fl', cedentId: 'c', cedentName: 'Florida Mutual',
          programmeName: 'FL Wind XL', treatyYear: 2027, office: 'BDA', status: 'BOUND', structure: 'OCC_XL', currency: 'USD',
          serverName: 's', edmDatabaseName: 'e', ertStatus: 'ERT_READY', totalTivM: 1000, priorTivM: null, yoyTivChangePct: null,
          locationCount: 10, limitM: 50, attachmentM: 5, signedLine: 1, regionPerils: ['US-FL-WS'], perils: ['WS'],
          granularTivM: { 'US-FL-WS': 1000 }, segmentTivM: { RESIDENTIAL: 1000 }, linkedEdmDatabaseName: null,
          linkedViaCatModelJob: null, geographies: [], constructionMix: {}, distanceToCoastMix: {},
          layers: [{ layerId: 'l1', layerCode: 'L1', layerType: 'OCC_XL', name: '1st FL XL', attachmentM: 5, limitM: 50, signedLine: 1 }],
        });
      }
      return json({});
    });

    const progs = [{ programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', treatyYear: 2027, status: 'BOUND' }] as unknown as ProgrammeDeal[];
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench
          embedded
          initialSubView="portfolio"
          programmes={progs}
          selectedProgId="prog-fl"
          onSelectProgramme={(id) => opened.push(id)}
        />
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByTestId('ee-draw-shape-btn'));
    const fileInput = document.querySelector('input[type="file"][accept=".geojson,.json"]') as HTMLInputElement;
    const geojson = JSON.stringify({
      type: 'Polygon',
      coordinates: [[[-80.4, 25.55], [-80.0, 25.55], [-80.0, 25.95], [-80.4, 25.95], [-80.4, 25.55]]],
    });
    const file = new File([geojson], 'miami.geojson', { type: 'application/geo+json' });
    Object.defineProperty(file, 'text', { value: async () => geojson });
    fireEvent.change(fileInput, { target: { files: [file] } });

    const programmeLink = await screen.findByTestId('ee-drawn-shape-programme-prog-fl');
    expect(programmeLink.textContent).toContain('Florida Mutual');
    fireEvent.click(programmeLink);
    expect(opened).toEqual(['prog-fl']);
  });
});
