/**
 * Ensemble county strike-probability overlay.
 * Ported from ExposureEclipse (`frontend/src/components/Map/StrikeProbabilityLayer.tsx`).
 */

import mapboxgl, { type GeoJSONSource, type Map as MbMap } from 'mapbox-gl';
import { useEffect } from 'react';
import type { CountyStrikeProb, EnsembleRiskResponse } from './weatherTypes';

const SRC = 'ee-ensemble-strike';
const LAYER_CIRCLE = 'ee-ensemble-strike-circle';
const LAYER_LABEL = 'ee-ensemble-strike-label';

const STRIKE_PROB_COLOR: unknown[] = [
  'interpolate',
  ['linear'],
  ['get', 'strikeProbability'],
  0.05, '#bfdbfe',
  0.2, '#fef3c7',
  0.4, '#fb923c',
  0.6, '#dc2626',
  0.8, '#7f1d1d',
  1.0, '#3b0764',
];

interface Props {
  map: MbMap | null;
  show: boolean;
  data: EnsembleRiskResponse | null | undefined;
}

function buildFC(counties: CountyStrikeProb[]): GeoJSON.FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: counties.map((c) => ({
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [c.centroidLon, c.centroidLat] },
      properties: {
        geoid: c.geoid,
        name: c.name,
        stateUsps: c.stateUsps,
        strikeProbability: c.strikeProbability,
        memberCount: c.memberCount,
        ensembleTotal: c.ensembleTotal,
        maxIntensityKt: c.maxIntensityKt,
      },
    })),
  };
}

export function StrikeProbabilityLayer({ map, show, data }: Props) {
  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const counties = show ? data?.strikeByCounty ?? [] : [];
      const fc = buildFC(counties);
      const existing = map.getSource(SRC) as GeoJSONSource | undefined;
      if (existing) existing.setData(fc);
      else map.addSource(SRC, { type: 'geojson', data: fc });

      if (!map.getLayer(LAYER_CIRCLE)) {
        map.addLayer({
          id: LAYER_CIRCLE,
          type: 'circle',
          source: SRC,
          paint: {
            'circle-radius': [
              'interpolate',
              ['linear'],
              ['get', 'strikeProbability'],
              0.05, 4,
              0.3, 9,
              0.6, 14,
              1.0, 20,
            ] as unknown as never,
            'circle-color': STRIKE_PROB_COLOR as unknown as never,
            'circle-opacity': 0.75,
            'circle-stroke-color': '#0f172a',
            'circle-stroke-width': 0.8,
            'circle-stroke-opacity': 0.65,
          },
        });
      }
      if (!map.getLayer(LAYER_LABEL)) {
        map.addLayer({
          id: LAYER_LABEL,
          type: 'symbol',
          source: SRC,
          minzoom: 5,
          layout: {
            'text-field': [
              'concat',
              ['to-string', ['round', ['*', ['get', 'strikeProbability'], 100]]],
              '%',
            ] as unknown as never,
            'text-size': 10,
            'text-anchor': 'center',
          },
          paint: {
            'text-color': '#0f172a',
            'text-halo-color': '#ffffff',
            'text-halo-width': 1.2,
          },
        });
      }
      const vis = show ? 'visible' : 'none';
      for (const id of [LAYER_CIRCLE, LAYER_LABEL]) {
        if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', vis);
      }
    };
    if (map.isStyleLoaded()) apply();
    else map.once('style.load', apply);
  }, [map, show, data]);

  useEffect(() => {
    if (!map) return;
    let popup: mapboxgl.Popup | null = null;
    const onEnter = (e: mapboxgl.MapMouseEvent) => {
      const f = (e as unknown as { features?: mapboxgl.GeoJSONFeature[] }).features?.[0];
      if (!f?.properties) return;
      const p = f.properties as {
        name?: string;
        stateUsps?: string;
        strikeProbability?: number;
        memberCount?: number;
        ensembleTotal?: number;
        maxIntensityKt?: number;
      };
      popup?.remove();
      popup = new mapboxgl.Popup({ closeButton: false, closeOnClick: false })
        .setLngLat(e.lngLat)
        .setHTML(
          `<div style="font-size:11px;line-height:1.4;min-width:190px">
            <div style="font-weight:700">${p.name ?? ''}, ${p.stateUsps ?? ''}</div>
            <div>P(strike): <strong>${((p.strikeProbability ?? 0) * 100).toFixed(0)}%</strong> · ${p.memberCount ?? 0}/${p.ensembleTotal ?? 0} members</div>
            <div style="color:#64748b">Peak intensity: ${p.maxIntensityKt ?? 0} kt</div>
          </div>`,
        )
        .addTo(map);
      map.getCanvas().style.cursor = 'pointer';
    };
    const onLeave = () => {
      popup?.remove();
      popup = null;
      map.getCanvas().style.cursor = '';
    };
    const reg = () => {
      if (map.getLayer(LAYER_CIRCLE)) {
        map.on('mouseenter', LAYER_CIRCLE, onEnter as never);
        map.on('mouseleave', LAYER_CIRCLE, onLeave);
      }
    };
    if (map.isStyleLoaded()) reg();
    else map.once('idle', reg);
    return () => {
      try {
        map.off('mouseenter', LAYER_CIRCLE, onEnter as never);
        map.off('mouseleave', LAYER_CIRCLE, onLeave);
      } catch {
        /* ignore */
      }
      popup?.remove();
    };
  }, [map]);

  return null;
}
