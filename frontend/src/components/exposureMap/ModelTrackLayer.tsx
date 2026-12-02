/**
 * ATCF a-deck spaghetti tracks (GFS, ECMWF, GEFS, ECMWF-ENS, HWRF/HAFS, AI)
 * plus optional consensus ensemble envelope polygon.
 * Ported from ExposureEclipse (`frontend/src/components/Map/ModelTrackLayer.tsx`).
 */

import mapboxgl, { type GeoJSONSource, type Map as MbMap } from 'mapbox-gl';
import { useEffect } from 'react';
import type { ModelFamily, ModelTrack, ModelTracksResponse } from './weatherTypes';

export const FAMILY_COLOR: Record<ModelFamily, string> = {
  official: '#0f172a',
  consensus: '#7f1d1d',
  ai: '#a855f7',
  gfs_det: '#dc2626',
  gefs_mean: '#f97316',
  gefs_ens: '#94a3b8',
  ecmwf_det: '#1e3a8a',
  ecmwf_mean: '#2563eb',
  ecmwf_ens: '#bfdbfe',
  regional: '#059669',
  cmc: '#7c3aed',
  ukmet: '#0891b2',
  navgem: '#eab308',
  baseline: '#a1a1aa',
  analysis: '#6b7280',
  other: '#a1a1aa',
};

const FAMILY_WIDTH: Record<ModelFamily, number> = {
  official: 3.5,
  consensus: 2.8,
  ai: 2.4,
  gfs_det: 2.4,
  gefs_mean: 2.2,
  gefs_ens: 1.1,
  ecmwf_det: 2.4,
  ecmwf_mean: 2.2,
  ecmwf_ens: 1.1,
  regional: 2.0,
  cmc: 1.8,
  ukmet: 1.8,
  navgem: 1.8,
  baseline: 1.4,
  analysis: 1.4,
  other: 1.4,
};

const SRC_TRACKS = 'ee-model-tracks';
const SRC_END = 'ee-model-tracks-end';
const SRC_ENV = 'ee-model-envelope';
const LAYER_ENV_FILL = 'ee-model-envelope-fill';
const LAYER_ENV_LINE = 'ee-model-envelope-line';
const LAYER_TRACKS = 'ee-model-tracks-line';
const LAYER_END = 'ee-model-tracks-end-label';

interface Props {
  map: MbMap | null;
  show: boolean;
  data: ModelTracksResponse | null | undefined;
  visibleFamilies?: Set<ModelFamily>;
  showEnvelope?: boolean;
}

const FAMILY_MATCH_COLOR: unknown[] = [
  'match',
  ['get', 'family'],
  ...Object.entries(FAMILY_COLOR).flatMap(([f, c]) => [f, c]),
  '#a1a1aa',
];

const FAMILY_MATCH_WIDTH: unknown[] = [
  'match',
  ['get', 'family'],
  ...Object.entries(FAMILY_WIDTH).flatMap(([f, w]) => [f, w]),
  1.5,
];

function buildTracksFC(tracks: ModelTrack[], allowed?: Set<ModelFamily>): GeoJSON.FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: tracks
      .filter((t) => (!allowed || allowed.has(t.family)) && t.fixes.length >= 2)
      .map((t) => ({
        type: 'Feature' as const,
        geometry: {
          type: 'LineString' as const,
          coordinates: t.fixes.map((f) => [f.lon, f.lat]),
        },
        properties: {
          techId: t.techId,
          label: t.label,
          family: t.family,
          maxHours: t.fixes[t.fixes.length - 1]!.hoursOut,
        },
      })),
  };
}

function buildEndPointsFC(tracks: ModelTrack[], allowed?: Set<ModelFamily>): GeoJSON.FeatureCollection {
  const skip = new Set<ModelFamily>(['gefs_ens', 'ecmwf_ens', 'analysis', 'baseline', 'other']);
  return {
    type: 'FeatureCollection',
    features: tracks
      .filter((t) => (!allowed || allowed.has(t.family)) && t.fixes.length >= 2 && !skip.has(t.family))
      .map((t) => {
        const end = t.fixes[t.fixes.length - 1]!;
        return {
          type: 'Feature' as const,
          geometry: { type: 'Point' as const, coordinates: [end.lon, end.lat] },
          properties: { techId: t.techId, label: t.label, family: t.family },
        };
      }),
  };
}

export function ModelTrackLayer({ map, show, data, visibleFamilies, showEnvelope = true }: Props) {
  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const tracks = show ? data?.tracks ?? [] : [];
      const tracksFc = buildTracksFC(tracks, visibleFamilies);
      const endFc = buildEndPointsFC(tracks, visibleFamilies);
      const envFc: GeoJSON.FeatureCollection = {
        type: 'FeatureCollection',
        features:
          show && showEnvelope && data?.envelope && data.envelope.ring.length >= 4
            ? [
                {
                  type: 'Feature',
                  geometry: { type: 'Polygon', coordinates: [data.envelope.ring] },
                  properties: { membersUsed: data.envelope.membersUsed },
                },
              ]
            : [],
      };

      for (const [id, fc] of [
        [SRC_ENV, envFc],
        [SRC_TRACKS, tracksFc],
        [SRC_END, endFc],
      ] as const) {
        const existing = map.getSource(id) as GeoJSONSource | undefined;
        if (existing) existing.setData(fc);
        else map.addSource(id, { type: 'geojson', data: fc });
      }

      if (!map.getLayer(LAYER_ENV_FILL)) {
        map.addLayer({
          id: LAYER_ENV_FILL,
          type: 'fill',
          source: SRC_ENV,
          paint: { 'fill-color': '#6366f1', 'fill-opacity': 0.12 },
        });
      }
      if (!map.getLayer(LAYER_ENV_LINE)) {
        map.addLayer({
          id: LAYER_ENV_LINE,
          type: 'line',
          source: SRC_ENV,
          paint: { 'line-color': '#4f46e5', 'line-width': 1.5, 'line-dasharray': [3, 2] },
        });
      }
      if (!map.getLayer(LAYER_TRACKS)) {
        map.addLayer({
          id: LAYER_TRACKS,
          type: 'line',
          source: SRC_TRACKS,
          paint: {
            'line-color': FAMILY_MATCH_COLOR as unknown as never,
            'line-width': FAMILY_MATCH_WIDTH as unknown as never,
            'line-opacity': [
              'case',
              ['==', ['get', 'family'], 'gefs_ens'], 0.55,
              ['==', ['get', 'family'], 'ecmwf_ens'], 0.6,
              0.9,
            ] as unknown as never,
          },
          layout: { 'line-cap': 'round', 'line-join': 'round' },
        });
      }
      if (!map.getLayer(LAYER_END)) {
        map.addLayer({
          id: LAYER_END,
          type: 'symbol',
          source: SRC_END,
          minzoom: 3.5,
          layout: {
            'text-field': ['get', 'techId'] as unknown as never,
            'text-size': 10,
            'text-offset': [0, 0.9] as unknown as never,
            'text-anchor': 'top',
          },
          paint: {
            'text-color': FAMILY_MATCH_COLOR as unknown as never,
            'text-halo-color': '#ffffff',
            'text-halo-width': 1.5,
          },
        });
      }
      const vis = show ? 'visible' : 'none';
      for (const id of [LAYER_ENV_FILL, LAYER_ENV_LINE, LAYER_TRACKS, LAYER_END]) {
        if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', vis);
      }
    };
    if (map.isStyleLoaded()) apply();
    else map.once('style.load', apply);
  }, [map, show, data, visibleFamilies, showEnvelope]);

  useEffect(() => {
    if (!map) return;
    let popup: mapboxgl.Popup | null = null;
    const onEnter = (e: mapboxgl.MapMouseEvent) => {
      const f = (e as unknown as { features?: mapboxgl.GeoJSONFeature[] }).features?.[0];
      if (!f?.properties) return;
      const p = f.properties as { techId?: string; label?: string; family?: ModelFamily; maxHours?: number };
      popup?.remove();
      popup = new mapboxgl.Popup({ closeButton: false, closeOnClick: false })
        .setLngLat(e.lngLat)
        .setHTML(
          `<div style="font-size:11px;line-height:1.4">
            <div style="display:flex;align-items:center;gap:6px">
              <span style="display:inline-block;width:12px;height:3px;background:${FAMILY_COLOR[p.family ?? 'other'] ?? '#94a3b8'}"></span>
              <strong>${p.label ?? p.techId}</strong>
            </div>
            <div style="color:#64748b">Tech: <code>${p.techId}</code> · T+${p.maxHours ?? 0}h</div>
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
      if (map.getLayer(LAYER_TRACKS)) {
        map.on('mouseenter', LAYER_TRACKS, onEnter as never);
        map.on('mouseleave', LAYER_TRACKS, onLeave);
      }
    };
    if (map.isStyleLoaded()) reg();
    else map.once('idle', reg);
    return () => {
      try {
        map.off('mouseenter', LAYER_TRACKS, onEnter as never);
        map.off('mouseleave', LAYER_TRACKS, onLeave);
      } catch {
        /* ignore */
      }
      popup?.remove();
    };
  }, [map]);

  return null;
}
