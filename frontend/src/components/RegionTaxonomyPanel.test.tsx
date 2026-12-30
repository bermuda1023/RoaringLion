// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SettingsPage } from '../pages/SettingsPage';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Settings Region Mapping & RMS RDM UI', () => {
  it('edits firm region mappings, previews area resolution, and persists via PUT', async () => {
    const savedBodies: Record<string, unknown>[] = [];
    const initialTaxonomy = {
      active: false,
      source: 'default',
      version: 1,
      updatedAt: '',
      updatedBy: '',
      regions: [
        { regionCode: 'US-GULF', label: 'US Gulf', country: 'US', areas: ['US-TX', 'US-LA', 'US-AL'] },
      ],
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/api/settings/region-taxonomy/preview') && method === 'POST') {
        return json({
          active: true,
          items: [
            {
              sourceKey: 'US-TX-WS',
              area: 'US-TX',
              peril: 'WS',
              mappedRegion: 'US-GULF',
              mappedRegionLabel: 'US Gulf',
              mappedRegionPeril: 'US-GULF-WS',
              matchedRule: true,
            },
          ],
          groupedCounts: { 'US-GULF-WS': 1 },
        });
      }
      if (url.includes('/api/settings/region-taxonomy') && method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        savedBodies.push(body);
        return json({ ...body, source: 'saved', version: 2, updatedAt: '2026-12-29T21:00:00Z', updatedBy: 'James' });
      }
      if (url.includes('/api/settings/region-taxonomy')) {
        return json(initialTaxonomy);
      }
      return json({});
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <SettingsPage onBack={() => undefined} initialSection="regions" />
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId('region-taxonomy-panel')).toBeTruthy();
    expect(await screen.findByTestId('region-row-US-GULF')).toBeTruthy();

    // Add a new custom firm region and activate mapping
    fireEvent.change(screen.getByLabelText('New region code'), { target: { value: 'US-FL' } });
    fireEvent.change(screen.getByLabelText('New region label'), { target: { value: 'Florida' } });
    fireEvent.change(screen.getByLabelText('New region areas'), { target: { value: 'US-FL, US-FL-TRI' } });
    fireEvent.click(screen.getByTestId('add-region-btn'));

    fireEvent.click(screen.getByTestId('region-taxonomy-active-toggle'));
    fireEvent.click(screen.getByTestId('preview-region-mapping-btn'));
    expect(await screen.findByText('US-GULF-WS')).toBeTruthy();

    fireEvent.click(screen.getByTestId('save-region-taxonomy-btn'));
    await waitFor(() => expect(savedBodies.length).toBe(1));
    expect(savedBodies[0].active).toBe(true);
    const savedRegions = savedBodies[0].regions as { regionCode: string; areas: string[] }[];
    expect(savedRegions.map((r) => r.regionCode)).toEqual(['US-GULF', 'US-FL']);
  });

  it('saves Moody RMS RDM SQL Server direct-pull settings from Cat Model Connections', async () => {
    const savedBodies: Record<string, unknown>[] = [];
    const baseConn = {
      airHost: '',
      airEndpointPath: '/FEP/AirServiceFacade.svc',
      airReEndpointPath: '/FEP/VeriskServiceFacade.svc',
      airAuthMode: 'NTLM',
      airUsername: '',
      airHasPassword: false,
      airLicenseUid: '',
      airBusinessUnitSid: 1,
      airSqlInstanceSid: 1,
      airVerifySsl: true,
      airSqlServerUri: '',
      airLiveConfigured: false,
      synergyTokenUrl: '',
      synergyClientId: '',
      synergyHasClientSecret: false,
      synergyScope: '',
      synergyLiveConfigured: false,
      rmsBaseUrl: '',
      rmsTenant: 'us-east-1',
      rmsAuthMode: 'API_KEY',
      rmsClientId: '',
      rmsHasApiKey: false,
      rmsLiveConfigured: false,
      rmsRdmHost: '',
      rmsRdmDatabase: '',
      rmsRdmAuthMode: 'KERBEROS_AD',
      rmsRdmUsername: '',
      rmsRdmHasPassword: false,
      rmsRdmDriver: 'ODBC Driver 18 for SQL Server',
      rmsRdmDefaultPerspective: 'RL',
      rmsRdmDefaultGranularity: 'STATE',
      rmsRdmSchemaOverrides: {},
      rmsRdmLiveConfigured: false,
      primaryRollupVendor: 'RMS',
      defaultExposureSource: 'RMS',
      updatedAt: '',
    };

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/api/settings/cat-model-connections') && method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        savedBodies.push(body);
        return json({ ...baseConn, ...body, rmsRdmLiveConfigured: true });
      }
      if (url.includes('/api/settings/cat-model-connections')) {
        return json(baseConn);
      }
      return json({});
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <SettingsPage onBack={() => undefined} initialSection="cat-models" />
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId('rms-rdm-card')).toBeTruthy();
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    // Wait until useEffect([connQ.data]) finishes hydrating controlled inputs
    expect(await screen.findByDisplayValue('us-east-1')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('RMS RDM SQL Server Host'), {
      target: { value: 'sql-rms.corp.internal,1433' },
    });
    fireEvent.change(screen.getByLabelText('RMS RDM Database Name'), {
      target: { value: 'RMS_RDM_2027' },
    });
    fireEvent.click(screen.getByTestId('save-cat-model-connections-btn'));

    await waitFor(() => expect(savedBodies.length).toBe(1));
    expect(savedBodies[0]).toMatchObject({
      rmsRdmHost: 'sql-rms.corp.internal,1433',
      rmsRdmDatabase: 'RMS_RDM_2027',
      rmsRdmDefaultPerspective: 'RL',
      rmsRdmDefaultGranularity: 'STATE',
    });
  });
});
