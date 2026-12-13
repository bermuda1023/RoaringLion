// @vitest-environment jsdom
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  insertMarkdownTable,
  MemoMarkdown,
  prefixLines,
  refreshNotesLabel,
  wrapSelection,
} from './memoMarkdown';

const NOTE = [
  '## Layer snapshot',
  '',
  '- **Limit:** USD 40m xs USD 10m.',
  '- *ROL:* 12.5%.',
  '',
  '| Layer | Limit | ROL |',
  '| --- | ---: | ---: |',
  '| 1 | 40m | 12.5% |',
  '| 2 | 20m | 8% |',
  '',
  '1. Hold the line.',
  '2. Review the burn.',
].join('\n');

describe('underwriting note markdown', () => {
  it('renders headings, bold lead-ins, lists, and a GFM table', () => {
    const { container } = render(<MemoMarkdown source={NOTE} />);
    expect(screen.getByRole('heading', { name: 'Layer snapshot' }).tagName).toBe('H2');
    expect(screen.getByText('Limit:').tagName).toBe('STRONG');
    expect(screen.getByText('ROL:').tagName).toBe('EM');
    expect(screen.getAllByRole('list').length).toBe(2);
    const table = container.querySelector('table');
    expect(table).toBeTruthy();
    expect(table?.className).toContain('uw-memo-table');
    expect(container.querySelector('.uw-memo-table-wrap')).toBeTruthy();
    const headers = [...container.querySelectorAll('th')].map((cell) => cell.textContent);
    expect(headers).toEqual(['Layer', 'Limit', 'ROL']);
    const body = [...container.querySelectorAll('tbody td')].map((cell) => cell.textContent);
    expect(body).toEqual(['1', '40m', '12.5%', '2', '20m', '8%']);
    expect(screen.getByText('Hold the line.')).toBeTruthy();
    expect(container.querySelector('ol')).toBeTruthy();
  });

  it('keeps plain text and refuses raw HTML', () => {
    const source = [
      'From the submission: Limit USD 40m.',
      'Deposit USD 8m.',
      '',
      '<script>alert(1)</script>',
      '<img src=x onerror=alert(1)>',
      '[click](javascript:alert(1))',
      '[slip](https://example.test/slip)',
    ].join('\n');
    const { container } = render(<MemoMarkdown source={source} />);
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('[onerror]')).toBeNull();
    expect(container.innerHTML.toLowerCase()).not.toContain('<script');
    expect(screen.getByText(/<script>alert\(1\)<\/script>/)).toBeTruthy();
    expect(screen.getByText(/<img src=x onerror=alert\(1\)>/)).toBeTruthy();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
    expect(screen.getByText('[click](javascript:alert(1))')).toBeTruthy();
    const link = screen.getByRole('link', { name: 'slip' });
    expect(link.getAttribute('href')).toBe('https://example.test/slip');
    expect(link.getAttribute('rel')).toContain('noreferrer');
    expect(screen.getByText('From the submission: Limit USD 40m.')).toBeTruthy();
    expect(screen.getByText('Deposit USD 8m.')).toBeTruthy();
  });

  it('applies toolbar edits as markdown', () => {
    expect(wrapSelection('Limit', 0, 5, '**', '**').value).toBe('**Limit**');
    expect(wrapSelection('', 0, 0, '*', '*').value).toBe('*text*');
    expect(prefixLines('Limit', 0, 5, '## ').value).toBe('## Limit');
    expect(prefixLines('- Limit', 2, 2, '- ').value).toBe('- Limit');
    const table = insertMarkdownTable('Note', 4, 4);
    expect(table.value).toContain('| Item | Figure |');
    expect(table.value).toContain('| --- | --- |');
  });

  it('never labels a refresh as 0/N', () => {
    expect(refreshNotesLabel(null)).toBe('Refresh notes');
    expect(refreshNotesLabel({ completed: 0, total: 0 })).toBe('Refreshing notes...');
    expect(refreshNotesLabel({ completed: 0, total: 6 })).toBe('Refreshing notes...');
    expect(refreshNotesLabel({ completed: 0, total: 1 })).toBe('Refreshing notes...');
    expect(refreshNotesLabel({ completed: 1, total: 6 })).toBe('Refreshing notes... 1/6');
    expect(refreshNotesLabel({ completed: 5, total: 6 })).toBe('Refreshing notes... 5/6');
    expect(refreshNotesLabel({ completed: 6, total: 6 })).toBe('Refreshing notes...');
    expect(refreshNotesLabel({ completed: 0, total: 6 })).not.toMatch(/0\/6/);
  });
});
