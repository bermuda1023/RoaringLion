// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_SSHWS } from '../utils/hurricaneLoss';
import { HurricaneImpactPanel, type HurricaneImpactResponse, type PricedCounty } from './HurricaneImpactPanel';

afterEach(() => cleanup());

const lee: PricedCounty = {
  geoid: '12071',
  geographyId: 'US-FL-12071',
  name: 'Lee',
  state: 'FL',
  lat: 26.6,
  lon: -81.8,
  maxWindKt: 135,
  maxWindMph: 155.4,
  maxCategory: 4,
  closestDistanceNm: 5,
  rmaxAtClosestNm: 15,
  rmaxSource: 'willoughby',
  windBands: [{ category: 4, areaFraction: 1, maxWindKt: 135 }],
  speedBins: [],
  hasTiv: true,
  tivM: 100,
  residentialTivM: 100,
  commercialTivM: 0,
  autoTivM: 0,
  pcsLossM: 6,
  customLossM: 7.8,
  programmeCount: 1,
  byProgramme: [{ programmeId: 'prog-fl', cedentName: 'Florida Mutual', programmeName: 'FL Wind XL', tivM: 100, lossMeanM: 7.8 }],
  exposedFraction: 1,
  loss: { mean: 7.8, low: 4, high: 12 },
};

function impact(stormId: string): HurricaneImpactResponse {
  return {
    stormId,
    stormName: stormId,
    year: 2022,
    synthetic: false,
    scope: 'portfolio',
    programmeId: null,
    programmeCount: 1,
    currency: 'USD',
    panelBand: { lowFactor: 0.6, highFactor: 1.8 },
    reconRmaxShare: 1,
    footprint: [],
    geojson: { type: 'FeatureCollection', features: [] },
    summary: {
      countiesImpacted: 1,
      countiesWithTiv: 1,
      peakWindKt: 135,
      peakWindMph: 155,
      scopeTivM: 100,
      tivInFieldM: 100,
      exposedFraction: 1,
      residentialTivM: 100,
      commercialTivM: 0,
      autoTivM: 0,
    },
    counties: [lee],
    tivBasis: 'note',
    notes: [],
  };
}

function Harness({ stormId, onSelect }: { stormId: string; onSelect: (geoid: string | null) => void }) {
  const [focused, setFocused] = useState<string | null>('12071');
  return (
    <>
      <button type="button" onClick={() => setFocused(null)}>
        change storm
      </button>
      <HurricaneImpactPanel
        data={impact(stormId)}
        rows={[lee]}
        totals={{ mean: 7.8, low: 4, high: 12 }}
        damageModel="custom"
        onDamageModel={() => {}}
        assumptions={DEFAULT_SSHWS}
        onAssumptions={() => {}}
        onCountyExposure={() => {}}
        onExport={() => {}}
        isLoading={false}
        error={null}
        selectedCountyGeoid={focused}
        onSelectCounty={(county) => {
          const geoid = county?.geoid ?? null;
          setFocused(geoid);
          onSelect(geoid);
        }}
      />
    </>
  );
}

describe('HurricaneImpactPanel county expansion', () => {
  it('collapses a shared county when focus clears, so the next click focuses it again', () => {
    const onSelect = vi.fn();
    render(<Harness stormId="AL092022" onSelect={onSelect} />);

    expect(screen.getByTestId('ee-impact-county-clients-12071')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'change storm' }));
    expect(screen.queryByTestId('ee-impact-county-clients-12071')).toBeNull();

    fireEvent.click(screen.getByTestId('ee-impact-county-row-12071'));
    expect(onSelect).toHaveBeenLastCalledWith('12071');
    expect(screen.getByTestId('ee-impact-county-clients-12071')).toBeTruthy();
  });

  it('rounds wind-band tooltip to 100% and uses exact per-programme PCS loss in pcs mode', () => {
    const multi: PricedCounty = {
      ...lee,
      windBands: [
        { category: 1, areaFraction: 0.046, maxWindKt: 75 },
        { category: 2, areaFraction: 0.107, maxWindKt: 90 },
        { category: 3, areaFraction: 0.135, maxWindKt: 108 },
        { category: 4, areaFraction: 0.304, maxWindKt: 130 },
        { category: 5, areaFraction: 0.408, maxWindKt: 145 },
      ],
      tivM: 200,
      pcsLossM: 30,
      programmeCount: 2,
      byProgramme: [
        { programmeId: 'p1', cedentName: 'Homeowners Co', programmeName: 'Res XL', tivM: 100, lossMeanM: 10, pcsLossM: 20 },
        { programmeId: 'p2', cedentName: 'Commercial Co', programmeName: 'Com XL', tivM: 100, lossMeanM: 10, pcsLossM: 10 },
      ],
      exposedFraction: 0.5,
      loss: { mean: 15, low: 9, high: 27 },
    };
    const { container } = render(
      <HurricaneImpactPanel
        data={{ ...impact('AL041992'), counties: [multi] }}
        rows={[multi]}
        totals={{ mean: 15, low: 9, high: 27 }}
        damageModel="pcs"
        onDamageModel={() => {}}
        assumptions={DEFAULT_SSHWS}
        onAssumptions={() => {}}
        onCountyExposure={() => {}}
        onExport={() => {}}
        isLoading={false}
        error={null}
        selectedCountyGeoid="12071"
      />,
    );
    const slices = container.querySelector('.ee-impact-slices');
    expect(slices?.getAttribute('title')).toBe('Cat 1 5% · Cat 2 11% · Cat 3 13% · Cat 4 30% · Cat 5 41%');
    const clientsText = screen.getByTestId('ee-impact-county-clients-12071').textContent ?? '';
    expect(clientsText).toContain('$10.0m');
    expect(clientsText).toContain('$5.0m');
  });

  it('opens a programme from the county client list', () => {
    const onOpenProgramme = vi.fn();
    render(
      <HurricaneImpactPanel
        data={impact('AL092022')}
        rows={[lee]}
        totals={{ mean: 7.8, low: 4, high: 12 }}
        damageModel="custom"
        onDamageModel={() => {}}
        assumptions={DEFAULT_SSHWS}
        onAssumptions={() => {}}
        onCountyExposure={() => {}}
        onExport={() => {}}
        isLoading={false}
        error={null}
        selectedCountyGeoid="12071"
        onOpenProgramme={onOpenProgramme}
      />,
    );
    fireEvent.click(screen.getByTestId('ee-impact-programme-prog-fl'));
    expect(onOpenProgramme).toHaveBeenCalledWith('prog-fl');
  });
});
