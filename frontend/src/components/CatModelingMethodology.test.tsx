// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buildAppPath, parseAppLocation } from '../utils/urlRouting';
import { CatModelingMethodology } from './CatModelingMethodology';

describe('CatModelingMethodology', () => {
  it('routes /models/method cleanly to the Cat Modeling Method sub-view', () => {
    const parsed = parseAppLocation({ pathname: '/models/method', hash: '' });
    expect(parsed.route.tab).toBe('modelsops');
    expect(parsed.route.subView).toBe('method');
    expect(buildAppPath({ tab: 'modelsops', programmeId: null, subView: 'method' })).toBe('/models/method');
  });

  it('renders all five methodology sections, visual charts, and sortable tables', () => {
    render(<CatModelingMethodology />);

    expect(screen.getByTestId('cat-modeling-methodology')).toBeTruthy();
    expect(screen.getByText(/1\. Vendor Loss Table Ingest/i)).toBeTruthy();
    expect(screen.getByText(/2\. 100,000-Year Shared Occurrence Clock/i)).toBeTruthy();
    expect(screen.getByText(/3\. Short YLTs & PLTs onto the 100,000-Year Book/i)).toBeTruthy();
    expect(screen.getByText(/4\. Two Orthogonal Axes: Model View vs\. Uplift View/i)).toBeTruthy();
    expect(screen.getByText(/5\. Master Catalogue & Cross-Vendor Roll-Up/i)).toBeTruthy();

    // Five visual SVG figures
    expect(screen.getAllByRole('img').length).toBe(5);

    // Tables sort cleanly without crashing
    const formatsTable = screen.getByTestId('method-formats-table');
    expect(formatsTable.textContent).toContain('RMS ELT');
    expect(formatsTable.textContent).toContain('AIR YELT / YLT');
    fireEvent.click(screen.getByRole('button', { name: 'Format' }));

    const presTable = screen.getByTestId('method-preservation-table');
    expect(presTable.textContent).toContain('Not recoverable without EDM/CEDE');
    fireEvent.click(screen.getByRole('button', { name: 'Dimension' }));

    // Copy uses "platform", never "the desk"
    expect(screen.getByTestId('cat-modeling-methodology').textContent?.toLowerCase()).not.toContain('the desk');
  });
});
