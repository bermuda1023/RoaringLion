// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ExposureMap } from '../components/ExposureMap';
import type { ProgrammeDeal } from '../types/contracts';
import { ExposureEclipseWorkbench } from './ExposureEclipseWorkbench';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Exposure & Map — Prior-Year Linkage, Spatial YoY, and Map-Driven EDM vs CEDE Diff', () => {
  it('removes Cat Model API & EDM Link, displays linked prior-year deal, and maps per-county YoY and EDM vs CEDE diffs', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;

      if (url.includes('/api/exposure/presets')) {
        return new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      if (url.includes('/structuring-breadcrumbs')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-farmers-us-27',
            linkedCount: 1,
            clfOnlyCount: 0,
            unlinkedCount: 0,
            sources: [
              {
                nodeId: 'loss_src',
                nodeName: 'Loss Source',
                simSetId: 'sim-air-1',
                perils: ['WS'],
                edmName: 'CEDE_FARMERS_2027_AIR',
                portfolioId: 'PORT_1_RES',
                sourceType: 'air_cede',
                vendor: 'AIR',
                lossRunId: 'job-air-1',
                status: 'linked',
                hasExposure: true,
              },
            ],
            activeExposureDbs: [
              {
                edmName: 'CEDE_FARMERS_2027_AIR',
                portfolioId: 'PORT_1_RES',
                sourceType: 'air_cede',
                perils: ['WS'],
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/compare-sources')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-farmers-us-27',
            peril: 'ALL',
            comparable: true,
            availableSources: [
              {
                edmName: 'DEMO_prog-farmers-us-27',
                sourceType: 'ert_fast_parquet',
                portfolioIds: ['PORT_1'],
                totalTivM: 804.7,
                locationCount: 2100,
              },
              {
                edmName: 'CEDE_FARMERS_2027_AIR',
                sourceType: 'air_cede',
                portfolioIds: ['PORT_1_RES'],
                totalTivM: 98.3,
                locationCount: 69,
              },
            ],
            leftEdm: 'DEMO_prog-farmers-us-27',
            rightEdm: 'CEDE_FARMERS_2027_AIR',
            leftSourceType: 'ert_fast_parquet',
            rightSourceType: 'air_cede',
            leftTotalTivM: 804.7,
            rightTotalTivM: 98.3,
            deltaTivM: -706.4,
            deltaPct: -87.78,
            geographies: [
              {
                geographyId: 'US-TX-48201',
                name: 'Harris, TX',
                state: 'TX',
                country: 'US',
                region: 'US-TX',
                lat: 29.76,
                lon: -95.37,
                perils: ['WS'],
                leftTivM: 475.6,
                rightTivM: 0.0,
                deltaTivM: -475.6,
                deltaPct: -100.0,
                leftLocationCount: 1200,
                rightLocationCount: 0,
                deltaLocationCount: -1200,
              },
              {
                geographyId: 'US-FL-12086',
                name: 'Miami-Dade, FL',
                state: 'FL',
                country: 'US',
                region: 'US-FL',
                lat: 25.76,
                lon: -80.19,
                perils: ['WS'],
                leftTivM: 329.1,
                rightTivM: 0.0,
                deltaTivM: -329.1,
                deltaPct: -100.0,
                leftLocationCount: 900,
                rightLocationCount: 0,
                deltaLocationCount: -900,
              },
              {
                geographyId: 'US-AL-01097',
                name: 'Mobile, AL',
                state: 'AL',
                country: 'US',
                region: 'US-AL',
                lat: 30.69,
                lon: -88.04,
                perils: ['WS'],
                leftTivM: 0.0,
                rightTivM: 98.3,
                deltaTivM: 98.3,
                deltaPct: 100.0,
                leftLocationCount: 0,
                rightLocationCount: 69,
                deltaLocationCount: 69,
              },
            ],
            topDivergentCounties: [],
            byState: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/exposure/programmes/prog-farmers-us-27')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-farmers-us-27',
            exposureEclipseProgrammeId: 'ee-farmers-27',
            cedentId: '',
            cedentName: 'Farmers Group',
            programmeName: 'US Wind Occ + Agg Tower',
            treatyYear: 2027,
            office: 'BDA',
            status: 'BOUND',
            structure: 'OCC_XL',
            currency: 'USD',
            serverName: '',
            edmDatabaseName: 'CEDE_FARMERS_2027_AIR',
            ertStatus: 'UPLOADED',
            totalTivM: 98.3,
            priorTivM: 550.0,
            yoyTivDeltaM: -451.7,
            yoyTivChangePct: -82.13,
            priorProgrammeId: 'prog-farmers-us-26',
            priorProgrammeName: 'US Wind Occ + Agg Tower (2026 Expiring)',
            priorTreatyYear: 2026,
            priorUniqueCode: 'RL-2026-001',
            priorEdmDatabaseName: 'DEMO_prog-farmers-us-26',
            locationCount: 69,
            limitM: 35,
            attachmentM: 95,
            signedLine: 0.5,
            regionPerils: ['US-AL-WS'],
            perils: ['WS'],
            granularTivM: { 'US-AL-WS': 98.3 },
            segmentTivM: {},
            linkedEdmDatabaseName: 'CEDE_FARMERS_2027_AIR',
            linkedViaCatModelJob: 'job-air-1',
            geographies: [
              {
                geographyId: 'US-AL-01097',
                name: 'Mobile, AL',
                country: 'US',
                region: 'US-AL',
                lat: 30.69,
                lon: -88.04,
                regionPeril: 'US-AL-WS',
                peril: 'WS',
                tivM: 98.3,
                buildingM: 60,
                contentsM: 28.3,
                biM: 10,
                locationCount: 69,
                coastalBand: 'a=> At the Coast',
                priorTivM: 74.3,
                yoyDeltaTivM: 24.0,
                yoyPct: 32.3,
                priorLocationCount: 55,
              },
            ],
            yoyGeographies: [
              {
                geographyId: 'US-AL-01097',
                name: 'Mobile, AL',
                country: 'US',
                region: 'US-AL',
                lat: 30.69,
                lon: -88.04,
                regionPeril: 'US-AL-WS',
                peril: 'WS',
                tivM: 98.3,
                buildingM: 60,
                contentsM: 28.3,
                biM: 10,
                locationCount: 69,
                coastalBand: 'a=> At the Coast',
                priorTivM: 74.3,
                yoyDeltaTivM: 24.0,
                yoyPct: 32.3,
                priorLocationCount: 55,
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
                tivM: 0.0,
                buildingM: 0,
                contentsM: 0,
                biM: 0,
                locationCount: 0,
                coastalBand: 'b=> 0 - 0.5 Miles from Coast',
                priorTivM: 475.7,
                yoyDeltaTivM: -475.7,
                yoyPct: -100.0,
                priorLocationCount: 1180,
              },
            ],
            constructionMix: {},
            distanceToCoastMix: {},
            layers: [
              {
                layerId: 'l1',
                layerCode: 'L1',
                layerType: 'OCC_XL',
                name: '1st Wind XL',
                attachmentM: 95,
                limitM: 35,
                signedLine: 0.5,
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 404 });
    });

    const progs = [
      {
        programmeId: 'prog-farmers-us-27',
        cedentName: 'Farmers Group',
        programmeName: 'US Wind Occ + Agg Tower',
        treatyYear: 2027,
        status: 'BOUND',
      },
    ] as unknown as ProgrammeDeal[];

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench
          programmes={progs}
          selectedProgId="prog-farmers-us-27"
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    const activeCard = await screen.findByTestId('ee-active-programme-card');

    // 1. Cat Model API & EDM Link card is deleted, while Region-Peril Footprint stays
    expect(screen.queryByText(/Cat Model API/i)).toBeNull();
    expect(screen.queryByRole('button', { name: /Run & Link/i })).toBeNull();
    expect(screen.getByText('Region-Peril Footprint')).toBeTruthy();

    // 2. Highlighted Active Programme card clearly shows the linked prior-year deal & YoY summary
    const priorBox = within(activeCard).getByTestId('ee-prior-year-link');
    expect(within(priorBox).getByText(/2026 · RL-2026-001/)).toBeTruthy();
    expect(within(priorBox).getByText(/US Wind Occ \+ Agg Tower \(2026 Expiring\)/)).toBeTruthy();
    expect(within(priorBox).getByText(/\$550\.0m/)).toBeTruthy();

    // 3. Clicking YoY activates spatial per-county YoY on the map (including dropped Harris, TX at -100% and Mobile, AL at +32.3%)
    fireEvent.click(screen.getByTestId('ee-yoy-btn'));
    await screen.findByTestId('ee-yoy-map-banner');
    const fallbackTable = document.querySelector('table.map-fallback-table');
    if (fallbackTable) {
      expect(within(fallbackTable as HTMLElement).getByText('Harris, TX')).toBeTruthy();
      expect(within(fallbackTable as HTMLElement).getByText('-100.0%')).toBeTruthy();
      expect(within(fallbackTable as HTMLElement).getByText('+32.3%')).toBeTruthy();
    }

    // 4. Clicking Compare EDM vs CEDE switches the map directly to spatial source diff (no old drawer tables)
    const compareBtn = await screen.findByTestId('ee-compare-edm-cede-btn');
    await waitFor(() => expect(compareBtn.textContent).toContain('(2)'));
    fireEvent.click(compareBtn);

    const compareBanner = await screen.findByTestId('ee-compare-edm-cede-panel');
    expect(screen.queryByText('Top Divergent Counties')).toBeNull();
    expect(screen.queryByText('State-Level Net TIV Deltas')).toBeNull();
    expect(within(compareBanner).getByLabelText('Left exposure database')).toBeTruthy();
    expect(within(compareBanner).getByLabelText('Right exposure database')).toBeTruthy();

    const diffMapTable = document.querySelector('table.map-fallback-table');
    if (diffMapTable) {
      expect(within(diffMapTable as HTMLElement).getByText('Miami-Dade, FL')).toBeTruthy();
      expect(within(diffMapTable as HTMLElement).getByText('-$475.6m')).toBeTruthy();
      expect(within(diffMapTable as HTMLElement).getByText('+$98.3m')).toBeTruthy();
    }
  });

  it('aggregates county baseline and current TIV accurately onto state diverging stops and deduplicates multi-peril diff points', () => {
    render(
      <ExposureMap
        currency="USD"
        title="State Diff Rollup"
        grainOverride="state"
        yoyMode
        diffConfig={{
          kind: 'SOURCE_DIFF',
          unit: 'USD_M',
          baselineLabel: 'RMS EDM',
          currentLabel: 'AIR CEDE',
          title: 'Source Diff Δ TIV',
        }}
        points={[
          // Multi-peril rows on Harris, TX: WS ($400m -> $0m) and CS ($150m -> $0m) -> max baseline is $400m
          {
            geographyId: 'US-TX-48201',
            name: 'Harris, TX',
            country: 'US',
            region: 'US-TX',
            lat: 29.76,
            lon: -95.37,
            tivM: 0,
            baselineTivM: 400,
            deltaTivM: -400,
            yoyPct: -100,
            peril: 'WS',
          },
          {
            geographyId: 'US-TX-48201',
            name: 'Harris, TX',
            country: 'US',
            region: 'US-TX',
            lat: 29.76,
            lon: -95.37,
            tivM: 0,
            baselineTivM: 150,
            deltaTivM: -150,
            yoyPct: -100,
            peril: 'CS',
          },
          // Second TX county: Galveston ($200m -> $0m) => TX state total delta = -$600m
          {
            geographyId: 'US-TX-48167',
            name: 'Galveston, TX',
            country: 'US',
            region: 'US-TX',
            lat: 29.3,
            lon: -94.8,
            tivM: 0,
            baselineTivM: 200,
            deltaTivM: -200,
            yoyPct: -100,
            peril: 'WS',
          },
          // AL county: Mobile ($0m -> $100m) => AL state total delta = +$100m
          {
            geographyId: 'US-AL-01097',
            name: 'Mobile, AL',
            country: 'US',
            region: 'US-AL',
            lat: 30.69,
            lon: -88.04,
            tivM: 100,
            baselineTivM: 0,
            deltaTivM: 100,
            yoyPct: 100,
            peril: 'WS',
          },
        ]}
      />,
    );

    // Legend reflects symmetric state-grain diverging range [-$600.0m .. +$600.0m] around $0.0m
    expect(screen.getByText('Source Diff Δ TIV')).toBeTruthy();
    expect(screen.getByText('-$600.0m')).toBeTruthy();
    expect(screen.getByText('+$600.0m')).toBeTruthy();
  });
});
