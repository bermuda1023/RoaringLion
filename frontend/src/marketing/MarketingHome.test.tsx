// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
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
    vi.spyOn(Storage.prototype, 'setItem');
    HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext;
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('opens a synthetic demo and leaves storage and the network alone', () => {
    render(<MarketingHome />);
    expect(screen.getByRole('heading', { level: 1, name: 'See the tail before you bind.' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Kraken' }).getAttribute('href')).toBe('/');
    expect(screen.getAllByRole('link', { name: 'Open the desk' }).every((link) => link.getAttribute('href') === '/structuring')).toBe(true);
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
  });

  it('shows every storm chapter when motion is reduced', () => {
    installMatchMedia(true);
    render(<MarketingHome />);
    expect(screen.getByRole('heading', { name: 'Follow the storm into the book' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Count value inside the footprint' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Pay the window you actually sold' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Buy the hedge that moves the tail' })).toBeTruthy();
  });
});
