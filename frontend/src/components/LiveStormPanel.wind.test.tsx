// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LiveStormPanel, type LiveWeatherControlsState } from './LiveStormPanel';

afterEach(() => {
  cleanup();
});

function weatherControls(onWindMode = vi.fn()): LiveWeatherControlsState {
  return {
    showGtwo: false,
    onToggleGtwo: vi.fn(),
    showNhcGis: false,
    onToggleNhcGis: vi.fn(),
    showModelTracks: false,
    onToggleModelTracks: vi.fn(),
    showStrikeProb: false,
    onToggleStrikeProb: vi.fn(),
    showObsStations: false,
    onToggleObsStations: vi.fn(),
    showSst: false,
    onToggleSst: vi.fn(),
    showSatellite: false,
    onToggleSatellite: vi.fn(),
    showRadar: false,
    onToggleRadar: vi.fn(),
    showLightning: false,
    onToggleLightning: vi.fn(),
    windMode: null,
    onWindMode,
    showWindParticles: false,
    onToggleWindParticles: vi.fn(),
  };
}

describe('LiveStormPanel wind-field buttons', () => {
  it('offers Obs−GFS, Obs−EC, and EC−GFS under Wind Field & NWP', () => {
    const onWindMode = vi.fn();
    render(
      <LiveStormPanel
        open
        collapsed={false}
        onCollapsed={vi.fn()}
        onClose={vi.fn()}
        listLoading={false}
        activeStormId={null}
        activeStorm={null}
        onPickStorm={vi.fn()}
        reconEnabled={false}
        onToggleRecon={vi.fn()}
        onRunCountyImpact={vi.fn()}
        onGenerateCustomStorm={vi.fn()}
        generatingCustom={false}
        weatherControls={weatherControls(onWindMode)}
      />,
    );
    expect(screen.getByRole('button', { name: 'Obs−GFS' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Obs−EC' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'EC−GFS' }));
    expect(onWindMode).toHaveBeenCalledWith('diff-ec-gfs');
  });
});
