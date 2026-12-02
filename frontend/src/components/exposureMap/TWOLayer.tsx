/**
 * NHC Graphical Tropical Weather Outlook (GTWO) 7-day formation areas.
 * Ported from ExposureEclipse (`frontend/src/components/Map/TWOLayer.tsx`).
 */

import mapboxgl, { type GeoJSONSource, type Map as MbMap } from 'mapbox-gl';
import { useEffect } from 'react';
import type { GTWOArea, GTWOResponse } from './weatherTypes';

export const GTWO_BUCKET_COLOR: Record<string, string> = {
  none: '#94a3b8',
  low: '#facc15',
  medium: '#f97316',
  high: '#dc2626',
};

const SRC = 'ee-gtwo-areas';
const SRC_LABELS = 'ee-gtwo-areas-labels';
const LAYER_FILL = 'ee-gtwo-areas-fill';
const LAYER_LINE = 'ee-gtwo-areas-line';
const LAYER_LABEL = 'ee-gtwo-areas-label';

interface Props {
  map: MbMap | null;
  show: boolean;
  data: GTWOResponse | null | undefined;
}

function ringCentroid(ring: [number, number][]): [number, number] {
  let x = 0;
  let y = 0;
  const n = Math.max(1, ring.length - 1);
  for (let i = 0; i < n; i++) {
    x += ring[i]![0];
    y += ring[i]![1];
  }
  return [x / n, y / n];
}

function buildFC(areas: GTWOArea[]): GeoJSON.FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: areas.map((a, i) => ({
      type: 'Feature',
      id: i,
      geometry: { type: 'Polygon', coordinates: [a.ring] },
      properties: {
        basin: a.basin,
        chancePct: a.chancePct,
        chanceBucket: a.chanceBucket,
        label: a.label,
        description: a.description,
        color: GTWO_BUCKET_COLOR[a.chanceBucket] ?? '#94a3b8',
      },
    })),
  };
}

function buildLabelFC(areas: GTWOArea[]): GeoJSON.FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: areas.map((a, i) => {
      const [lon, lat] = a.marker ?? ringCentroid(a.ring);
      return {
        type: 'Feature',
        id: `label-${i}`,
        geometry: { type: 'Point', coordinates: [lon, lat] },
        properties: {
          chancePct: a.chancePct,
          chanceBucket: a.chanceBucket,
          color: GTWO_BUCKET_COLOR[a.chanceBucket] ?? '#94a3b8',
        },
      };
    }),
  };
}

export function TWOLayer({ map, show, data }: Props) {
  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const areas = show ? data?.areas ?? [] : [];
      const fc = buildFC(areas);
      const labelFc = buildLabelFC(areas);

      const s1 = map.getSource(SRC) as GeoJSONSource | undefined;
      if (s1) s1.setData(fc);
      else map.addSource(SRC, { type: 'geojson', data: fc });

      const s2 = map.getSource(SRC_LABELS) as GeoJSONSource | undefined;
      if (s2) s2.setData(labelFc);
      else map.addSource(SRC_LABELS, { type: 'geojson', data: labelFc });

      if (!map.getLayer(LAYER_FILL)) {
        map.addLayer({
          id: LAYER_FILL,
          type: 'fill',
          source: SRC,
          paint: {
            'fill-color': ['get', 'color'] as unknown as never,
            'fill-opacity': 0.28,
          },
        });
      }
      if (!map.getLayer(LAYER_LINE)) {
        map.addLayer({
          id: LAYER_LINE,
          type: 'line',
          source: SRC,
          paint: {
            'line-color': ['get', 'color'] as unknown as never,
            'line-width': 2,
            'line-opacity': 0.9,
          },
        });
      }
      if (!map.getLayer(LAYER_LABEL)) {
        map.addLayer({
          id: LAYER_LABEL,
          type: 'symbol',
          source: SRC_LABELS,
          layout: {
            'text-field': ['concat', ['to-string', ['get', 'chancePct']], '%'] as unknown as never,
            'text-size': 12,
            'text-anchor': 'center',
            'text-allow-overlap': true,
          },
          paint: {
            'text-color': '#0f172a',
            'text-halo-color': '#ffffff',
            'text-halo-width': 2,
          },
        });
      }
      const vis = show ? 'visible' : 'none';
      for (const id of [LAYER_FILL, LAYER_LINE, LAYER_LABEL]) {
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
      const p = f.properties as { label?: string; chancePct?: number; chanceBucket?: string; color?: string; description?: string };
      popup?.remove();
      popup = new mapboxgl.Popup({ closeButton: false, closeOnClick: false })
        .setLngLat(e.lngLat)
        .setHTML(
          `<div style="font-size:11px;line-height:1.4;max-width:280px">
            <div style="display:flex;align-items:center;gap:6px;margin-bottom:2px">
              <span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${p.color ?? '#94a3b8'}"></span>
              <strong>${p.label ?? 'GTWO Area'}</strong>
            </div>
            <div><strong>${p.chancePct ?? 0}%</strong> (${p.chanceBucket ?? 'none'}) · 7-day formation</div>
            ${p.description ? `<div style="color:#475569;font-size:10px;margin-top:2px">${p.description}</div>` : ''}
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
      if (map.getLayer(LAYER_FILL)) {
        map.on('mouseenter', LAYER_FILL, onEnter as never);
        map.on('mouseleave', LAYER_FILL, onLeave);
      }
    };
    if (map.isStyleLoaded()) reg();
    else map.once('idle', reg);
    return () => {
      try {
        map.off('mouseenter', LAYER_FILL, onEnter as never);
        map.off('mouseleave', LAYER_FILL, onLeave);
      } catch {
        /* ignore */
      }
      popup?.remove();
    };
  }, [map]);

  return null;
}
