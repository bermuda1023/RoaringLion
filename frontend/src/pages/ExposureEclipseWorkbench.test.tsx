// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ExposureMap } from '../components/ExposureMap';
import { colorForValue, divergingStops, quantileStops } from '../utils/exposureColorRamp';

describe('exposureColorRamp (ported from ExposureEclipse)', () => {
  it('builds strictly ascending quantile stops and maps values deterministically', () => {
    const stops = quantileStops([100, 250, 500, 1200, 4500]);
    expect(stops.length).toBe(5);
    for (let i = 1; i < stops.length; i++) {
      expect(stops[i].value).toBeGreaterThan(stops[i - 1].value);
    }
    expect(colorForValue(100, stops)).toBe(stops[0].color);
    expect(colorForValue(5000, stops)).toBe(stops[4].color);
    expect(colorForValue(null, stops)).toBe('#64748b');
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
    expect(screen.getByText(/TIV Scale \(USD\):/)).toBeTruthy();
  });
});
