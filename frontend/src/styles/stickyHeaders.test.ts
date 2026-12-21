// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';

// @ts-expect-error node builtin for the vitest runtime; the app tsconfig has no Node types
import { readFileSync } from 'node:fs';

const root = (globalThis as { process?: { cwd(): string } }).process?.cwd() ?? '.';
const indexCss = readFileSync(`${root}/src/index.css`, 'utf8');
const krakenCss = readFileSync(`${root}/src/styles/kraken-workflows.css`, 'utf8');
const eclipseCss = readFileSync(`${root}/src/styles/exposure-eclipse.css`, 'utf8');

function install(css: string) {
  const style = document.createElement('style');
  style.textContent = css;
  document.head.appendChild(style);
}

describe('sticky ledger headers', () => {
  it('does not pin every header, and does not let the ledger offset leak into nested tables', () => {
    const globalTh = indexCss.match(/th, td \{ padding: 10px 12px[\s\S]*?\nth \{([^}]+)\}/);
    expect(globalTh?.[1] ?? '').not.toMatch(/position:\s*sticky/);
    expect(indexCss).not.toMatch(/\.table-wrap \.dense-table th,\s*\.table-wrap \.dense-table td \{[^}]*overflow-wrap:\s*anywhere/);
    expect(indexCss).toContain('.dossier-expand-cell .table-wrap > table > thead > tr > th');
    expect(indexCss).toContain('.table-wrap > .ledger-table.dense-table > tbody > tr:not(.dossier-expand-row) > td');
    expect(krakenCss).toContain('.kraken-ledger .table-wrap > .ledger-table > thead > tr:first-child > th');
    expect(krakenCss).toContain('.kraken-ledger .table-wrap > .ledger-table > thead > .filter-row > th');
    expect(krakenCss).not.toMatch(/\.ledger-table thead tr:first-child th/);
    expect(krakenCss).not.toMatch(/\.ledger-table thead \.filter-row th/);
    expect(indexCss).toContain('.table-wrap > .dense-table:not(.ledger-table) > thead > tr > th.num');
    expect(indexCss).toMatch(/\.layer-terms:not\(\.has-custom-widths\) > table \{[^}]*width:\s*100%/);
    expect(indexCss).not.toMatch(/\.layer-terms:not\(\.has-custom-widths\) > table \{[^}]*max-content/);
    expect(indexCss).not.toMatch(/\.layer-terms \.ours \{[^}]*display:\s*flex/);
    expect(indexCss).toContain('.layer-terms td.ours');
    expect(indexCss).toMatch(/\.map-fallback-table thead th \{[^}]*position:\s*static/);
  });

  it('keeps the outer filters on the page pin and nested headers at the top of their own scroller', () => {
    install(indexCss);
    install(krakenCss);
    document.body.innerHTML = `
      <div class="kraken-ledger">
        <div class="table-wrap">
          <table class="ledger-table dense-table">
            <thead>
              <tr><th class="outer-head">Code</th></tr>
              <tr class="filter-row"><th class="outer-filter">Filter</th></tr>
            </thead>
            <tbody><tr><td>Closed</td></tr></tbody>
          </table>
        </div>
        <div class="table-wrap">
          <table class="ledger-table dense-table">
            <thead>
              <tr><th class="open-head">Code</th></tr>
              <tr class="filter-row"><th class="open-filter">Filter</th></tr>
            </thead>
            <tbody>
              <tr class="dossier-expand-row">
                <td class="dossier-expand-cell">
                  <div class="kpi">KPI</div>
                  <div class="table-wrap layer-terms">
                    <table>
                      <thead><tr><th class="layer-head"><span class="layer-th-label"><span class="layer-th-line">adequacy</span></span></th></tr></thead>
                      <tbody><tr><td class="layer-cell num">$17.5m</td><td class="layer-act">x</td></tr></tbody>
                    </table>
                  </div>
                  <div class="table-wrap table-scroll">
                    <table>
                      <thead><tr><th class="burn-head">Year</th></tr></thead>
                      <tbody><tr><td class="burn-cell">2018</td></tr></tbody>
                    </table>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div class="table-wrap">
        <table class="dense-table">
          <thead><tr><th class="plain-head">Credibility Blended EL</th></tr></thead>
          <tbody><tr><td class="plain-cell">$3.40m</td></tr></tbody>
        </table>
      </div>
    `;

    const outerHead = getComputedStyle(document.querySelector('.outer-head')!);
    const outerFilter = getComputedStyle(document.querySelector('.outer-filter')!);
    const openHead = getComputedStyle(document.querySelector('.open-head')!);
    const openFilter = getComputedStyle(document.querySelector('.open-filter')!);
    const layerHead = getComputedStyle(document.querySelector('.layer-head')!);
    const burnHead = getComputedStyle(document.querySelector('.burn-head')!);
    const plainHead = getComputedStyle(document.querySelector('.plain-head')!);
    const layerCell = getComputedStyle(document.querySelector('.layer-cell')!);
    const layerLine = getComputedStyle(document.querySelector('.layer-th-label')!);
    const dossier = getComputedStyle(document.querySelector('.dossier-expand-cell')!);

    expect(outerHead.position).toBe('sticky');
    expect(outerFilter.position).toBe('sticky');
    expect(outerHead.top).not.toBe('0px');
    expect(outerFilter.top).not.toBe(outerHead.top);
    expect(openHead.position).toBe('static');
    expect(openFilter.position).toBe('static');
    expect(layerHead.position).toBe('sticky');
    expect(layerHead.top).toBe('0px');
    expect(burnHead.top).toBe('0px');
    expect(plainHead.position).toBe('sticky');
    expect(plainHead.top).toBe('0px');
    expect(layerCell.overflow).toBe('hidden');
    expect(layerLine.overflowWrap).toBe('normal');
    expect(Number(dossier.zIndex)).toBeGreaterThan(Number(outerFilter.zIndex));
  });

  it('wraps narrow numeric headers and leaves the map fallback header in normal flow', () => {
    install(indexCss);
    install(eclipseCss);
    document.body.innerHTML = `
      <div class="table-wrap">
        <table class="dense-table">
          <thead>
            <tr>
              <th class="num ep-head"><button class="th-sort"><span>OEP TVaR</span></button></th>
            </tr>
          </thead>
        </table>
      </div>
      <div class="table-wrap">
        <table class="ledger-table dense-table">
          <thead>
            <tr>
              <th class="num ledger-num"><button class="th-sort"><span>Limit</span></button></th>
            </tr>
          </thead>
        </table>
      </div>
      <table class="map-fallback-table">
        <thead><tr><th class="geo-head">Geography</th></tr></thead>
        <tbody><tr><td class="geo-cell">Tokyo / Kanto</td></tr></tbody>
      </table>
      <div class="ee-rail">
        <table class="ee-table">
          <thead><tr><th class="ee-head">Geography</th></tr></thead>
          <tbody><tr><td>San Francisco</td></tr></tbody>
        </table>
      </div>
    `;

    const ep = getComputedStyle(document.querySelector('.ep-head')!);
    const epSort = getComputedStyle(document.querySelector('.ep-head .th-sort')!);
    const ledger = getComputedStyle(document.querySelector('.ledger-num .th-sort')!);
    const geo = getComputedStyle(document.querySelector('.geo-head')!);
    const ee = getComputedStyle(document.querySelector('.ee-head')!);

    expect(ep.whiteSpace).toBe('normal');
    expect(epSort.whiteSpace).toBe('normal');
    expect(ledger.whiteSpace).toBe('nowrap');
    expect(geo.position).toBe('static');
    expect(ee.position).toBe('sticky');
    expect(ee.top).toBe('0px');
  });
});
