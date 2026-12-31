// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { escapeHtml, safeCssColor } from './escapeHtml';

describe('escapeHtml', () => {
  it('escapes the five characters that can start markup or end an attribute', () => {
    expect(escapeHtml(`& < > " '`)).toBe('&amp; &lt; &gt; &quot; &#39;');
  });

  it('turns a script-carrying tag into plain text', () => {
    const hostile = '<img src=x onerror=alert(1)>';
    expect(escapeHtml(hostile)).toBe('&lt;img src=x onerror=alert(1)&gt;');

    const box = document.createElement('div');
    box.innerHTML = `<b>${escapeHtml(hostile)}</b>`;
    expect(box.querySelector('img')).toBeNull();
    expect(box.textContent).toBe(hostile);
  });

  it('cannot break out of a quoted attribute', () => {
    const box = document.createElement('div');
    box.innerHTML = `<span title="${escapeHtml('" onmouseover="alert(1)')}" data-v='${escapeHtml("' onclick='alert(2)")}'>x</span>`;
    const span = box.querySelector('span')!;
    expect(span.getAttributeNames().sort()).toEqual(['data-v', 'title']);
    expect(span.getAttribute('title')).toBe('" onmouseover="alert(1)');
    expect(span.getAttribute('data-v')).toBe("' onclick='alert(2)");
  });

  it('escapes an ampersand first, so an already escaped value is not turned back into markup', () => {
    expect(escapeHtml('&lt;script&gt;')).toBe('&amp;lt;script&amp;gt;');
  });

  it('leaves ordinary names unchanged', () => {
    expect(escapeHtml('Harbour Re Cat XL 2027 - 1st Layer (USD 25m xs 50m)')).toBe(
      'Harbour Re Cat XL 2027 - 1st Layer (USD 25m xs 50m)',
    );
    expect(escapeHtml('Côte d’Azur · 1-in-250')).toBe('Côte d’Azur · 1-in-250');
  });

  it('accepts values that are not strings', () => {
    expect(escapeHtml(null)).toBe('');
    expect(escapeHtml(undefined)).toBe('');
    expect(escapeHtml(0)).toBe('0');
    expect(escapeHtml(12.5)).toBe('12.5');
    expect(escapeHtml(false)).toBe('false');
    expect(escapeHtml({ toString: () => '<i>x</i>' })).toBe('&lt;i&gt;x&lt;/i&gt;');
  });
});

describe('safeCssColor', () => {
  it('keeps plain colours', () => {
    expect(safeCssColor('#94a3b8', '#000')).toBe('#94a3b8');
    expect(safeCssColor('#FFF', '#000')).toBe('#FFF');
    expect(safeCssColor('gray', '#000')).toBe('gray');
    expect(safeCssColor('rgba(220, 38, 38, 0.5)', '#000')).toBe('rgba(220, 38, 38, 0.5)');
    expect(safeCssColor(' #dc2626 ', '#000')).toBe('#dc2626');
  });

  it('falls back for anything that could carry more CSS or markup', () => {
    expect(safeCssColor('red;background:url(https://evil.example/x)', '#000')).toBe('#000');
    expect(safeCssColor('url(https://evil.example/x)', '#000')).toBe('#000');
    expect(safeCssColor('red"><img src=x onerror=alert(1)>', '#000')).toBe('#000');
    expect(safeCssColor('expression(alert(1))', '#000')).toBe('#000');
    expect(safeCssColor('', '#000')).toBe('#000');
    expect(safeCssColor(undefined, '#000')).toBe('#000');
    expect(safeCssColor(123, '#000')).toBe('#000');
    expect(safeCssColor(() => 'red', '#000')).toBe('#000');
  });
});
