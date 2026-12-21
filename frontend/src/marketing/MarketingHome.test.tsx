// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { parseAppLocation } from '../utils/urlRouting';
import { MarketingHome } from './MarketingHome';

function installMatchMedia(reduced: boolean, compact = false) {
  window.matchMedia = ((query: string) => ({
    matches: query.includes('prefers-reduced-motion') ? reduced : query.includes('max-width') ? compact : false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as typeof window.matchMedia;
}

describe('MarketingHome', () => {
  beforeEach(() => {
    installMatchMedia(false);
    vi.stubGlobal('fetch', vi.fn());
    vi.stubGlobal('ResizeObserver', class {
      observe() {}
      unobserve() {}
      disconnect() {}
    });
    vi.spyOn(Storage.prototype, 'setItem');
    HTMLMediaElement.prototype.play = () => Promise.resolve();
    HTMLMediaElement.prototype.pause = () => {};
    HTMLCanvasElement.prototype.getContext = (() => ({
      canvas: document.createElement('canvas'),
      clearRect() {},
      fillRect() {},
      getImageData: () => ({ data: [] }),
      putImageData() {},
      createImageData: () => [],
      setTransform() {},
      drawImage() {},
      save() {},
      restore() {},
      beginPath() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      stroke() {},
      translate() {},
      scale() {},
      rotate() {},
      arc() {},
      fill() {},
      rect() {},
      clip() {},
      fillText() {},
      strokeText() {},
      measureText: () => ({ width: 0 }),
      transform() {},
    })) as unknown as typeof HTMLCanvasElement.prototype.getContext;
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('opens a synthetic demo and leaves storage and the network alone', () => {
    render(<MarketingHome />);
    expect(screen.getByRole('heading', { level: 1, name: 'See the tail before you bind.' })).toBeTruthy();
    const video = document.querySelector('video');
    expect(video).not.toBeNull();
    expect(video?.getAttribute('poster')).toBe('/media/kraken-hero-poster.jpg');
    expect(video?.autoplay).toBe(true);
    expect(video?.getAttribute('preload')).toBe('auto');
    expect(video?.muted).toBe(true);
    expect(video?.loop).toBe(true);
    expect(video?.hasAttribute('playsinline') || video?.playsInline).toBe(true);
    expect(video?.querySelector('source')?.getAttribute('src')).toBe('/media/kraken-hero.mp4');
    expect(screen.getByRole('button', { name: /^(Play|Pause)$/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Unmute' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Kraken' }).getAttribute('href')).toBe('/');
    const openPlatform = screen.getAllByRole('link', { name: 'Open platform' });
    expect(openPlatform.length).toBeGreaterThan(0);
    for (const link of openPlatform) {
      expect(parseAppLocation({ pathname: link.getAttribute('href') ?? '', hash: '' })).toEqual({
        route: { tab: 'cms', programmeId: null, subView: null },
        redirectTo: null,
      });
    }
    expect(screen.getByRole('link', { name: 'Open Structuring Studio' }).getAttribute('href')).toBe('/structuring');
    expect(screen.getByRole('figure', { name: /Structuring graph from ground-up severity/ }).textContent).toContain('Loss on line');
    const graphs = screen.getAllByRole('img', { name: /Severity loads feed the occurrence layer and the aggregate layer/ });
    expect(graphs).toHaveLength(2);
    for (const graph of graphs) {
      expect(graph.getAttribute('aria-label')).toContain('unadjusted path');
      expect(graph.getAttribute('aria-label')).not.toMatch(/those three connect to the pricing output/);
    }
    expect(document.body.textContent).not.toMatch(/rate on line 2\.6/i);
    expect(screen.getByRole('heading', { level: 2, name: 'Place the storm on the exposure' })).toBeTruthy();
    const mapFigure = screen.getByRole('figure', { name: /Hurricane wind field making landfall on Florida counties/ });
    expect(mapFigure.textContent).toContain('Wind field');
    expect(mapFigure.textContent).toContain('County aggregate');
    expect(mapFigure.textContent).toContain('Footprint');
    expect(mapFigure.querySelectorAll('path').length).toBeGreaterThan(70);
    expect(mapFigure.textContent).not.toMatch(/TIV|\$|portfolio/i);
    expect(document.body.textContent?.toLowerCase()).not.toMatch(/\bdesk\b/);
    for (const href of ['/exposuremap', '/optimizer', '/contracts', '/retro', '/audit']) {
      expect(document.querySelector(`a[href="${href}"]`)).not.toBeNull();
    }

    fireEvent.click(screen.getByRole('button', { name: 'Try it' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog.textContent).toContain('nothing is saved');
    expect(dialog.textContent).toContain('USD millions');
    expect(dialog.textContent).toContain('Return period');
    expect(dialog.textContent).toContain('Exhaustion');
    expect(dialog.textContent).toContain('1-in-100');
    const before = screen.getByText(/Windstorm on this window/).textContent;
    fireEvent.click(screen.getByRole('radio', { name: 'Earthquake' }));
    const quake = screen.getByText(/Earthquake on this window/).textContent;
    expect(quake).not.toBe(before);
    fireEvent.change(screen.getByRole('slider', { name: 'Attachment' }), { target: { value: '200' } });
    expect(screen.getByText(/Earthquake on this window/).textContent).not.toBe(quake);
    fireEvent.click(screen.getByRole('radio', { name: 'Adjusted' }));
    expect(dialog.textContent).toContain('severity factor is 1.179');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();

    expect(fetch).not.toHaveBeenCalled();
    expect(localStorage.setItem).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toMatch(/[—–]/);
    expect(document.body.textContent?.toLowerCase()).not.toMatch(/seamless|elevate|reimagined/);
    expect(screen.getByRole('heading', { level: 2, name: 'See the solvers behind the price' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Frontier' }).getAttribute('aria-selected')).toBe('true');
    fireEvent.click(screen.getByRole('tab', { name: 'Euler capital' }));
    expect(screen.getByRole('heading', { level: 3, name: 'Split portfolio capital so the parts add up' })).toBeTruthy();
    expect(screen.getByText(/Acerbi and Tasche/)).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: 'Wind field' }));
    expect(screen.getByRole('heading', { level: 3, name: 'Place wind on the exposure from the track' })).toBeTruthy();
    expect(document.body.textContent).toContain('the platform');
    expect(document.body.textContent?.toLowerCase()).not.toMatch(/\bdesk\b/);
  });

  it('shows every platform decision when motion is reduced', () => {
    installMatchMedia(true);
    render(<MarketingHome />);
    expect(screen.getByRole('heading', { level: 2, name: 'Structuring Studio' })).toBeTruthy();
    expect(screen.getByRole('heading', { level: 2, name: 'Portfolio Returns' })).toBeTruthy();
    expect(screen.getByRole('heading', { level: 2, name: 'Optimizer' })).toBeTruthy();
    expect(screen.getByText(/Buy the hedge/)).toBeTruthy();
    expect(screen.getByText(/Recommend 45 percent/)).toBeTruthy();
  });
});
