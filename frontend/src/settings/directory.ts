import { fetchJson, postJson, putJson } from '../api/client';

export interface DirectoryEntry {
  id: string;
  name: string;
}

export interface BrokerContact {
  id: string;
  name: string;
  companyId: string | null;
  email: string | null;
  phone: string | null;
}

export interface DirectorySettings {
  underwriters: DirectoryEntry[];
  pricingAnalysts: DirectoryEntry[];
  brokerCompanies: DirectoryEntry[];
  brokerContacts: BrokerContact[];
  source: 'saved' | 'bootstrap';
}

export type DirectoryBody = Omit<DirectorySettings, 'source'>;

export const CREDIT_RATING_GROUPS: { label: string; options: string[] }[] = [
  {
    label: 'AM Best',
    options: ['AM Best A++', 'AM Best A+', 'AM Best A', 'AM Best A-', 'AM Best B++', 'AM Best B+', 'AM Best B'],
  },
  {
    label: 'S&P',
    options: ['S&P AAA', 'S&P AA+', 'S&P AA', 'S&P AA-', 'S&P A+', 'S&P A', 'S&P A-', 'S&P BBB+', 'S&P BBB'],
  },
  {
    label: 'Other',
    options: ['Collateralized', 'Unrated'],
  },
];

export const CREDIT_RATINGS = CREDIT_RATING_GROUPS.flatMap((group) => group.options);

function readEntries(raw: unknown): DirectoryEntry[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((row) => {
    if (!row || typeof row !== 'object') return [];
    const rec = row as Record<string, unknown>;
    const id = typeof rec.id === 'string' ? rec.id : '';
    const name = typeof rec.name === 'string' ? rec.name : '';
    if (!id || !name.trim()) return [];
    return [{ id, name }];
  });
}

function readContacts(raw: unknown): BrokerContact[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((row) => {
    if (!row || typeof row !== 'object') return [];
    const rec = row as Record<string, unknown>;
    const id = typeof rec.id === 'string' ? rec.id : '';
    const name = typeof rec.name === 'string' ? rec.name : '';
    if (!id || !name.trim()) return [];
    return [{
      id,
      name,
      companyId: typeof rec.companyId === 'string' && rec.companyId ? rec.companyId : null,
      email: typeof rec.email === 'string' && rec.email ? rec.email : null,
      phone: typeof rec.phone === 'string' && rec.phone ? rec.phone : null,
    }];
  });
}

export function emptyDirectory(): DirectorySettings {
  return {
    underwriters: [],
    pricingAnalysts: [],
    brokerCompanies: [],
    brokerContacts: [],
    source: 'bootstrap',
  };
}

export function normalizeDirectory(raw: unknown): DirectorySettings {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return emptyDirectory();
  const rec = raw as Record<string, unknown>;
  return {
    underwriters: readEntries(rec.underwriters),
    pricingAnalysts: readEntries(rec.pricingAnalysts),
    brokerCompanies: readEntries(rec.brokerCompanies),
    brokerContacts: readContacts(rec.brokerContacts),
    source: rec.source === 'saved' ? 'saved' : 'bootstrap',
  };
}

export function directoryBody(directory: DirectorySettings): DirectoryBody {
  return {
    underwriters: directory.underwriters,
    pricingAnalysts: directory.pricingAnalysts,
    brokerCompanies: directory.brokerCompanies,
    brokerContacts: directory.brokerContacts,
  };
}

export function withCurrentName(names: readonly string[], current: string): string[] {
  const value = current.trim();
  if (!value) return [...names];
  if (names.some((name) => name.toLowerCase() === value.toLowerCase())) return [...names];
  return [value, ...names];
}

/** Matching contacts for the placing broker. Every contact when that company has none. */
export function contactsForPlacingBroker(
  contacts: readonly BrokerContact[],
  companies: readonly DirectoryEntry[],
  placingBroker: string,
): BrokerContact[] {
  const company = companies.find((row) => row.name.toLowerCase() === placingBroker.trim().toLowerCase());
  if (!company) return [...contacts];
  const matched = contacts.filter((row) => row.companyId === company.id);
  return matched.length > 0 ? matched : [...contacts];
}

export function getDirectory(): Promise<DirectorySettings> {
  return fetchJson<unknown>('/api/settings/directory').then(normalizeDirectory);
}

export function putDirectory(body: DirectoryBody): Promise<DirectorySettings> {
  return putJson<unknown>('/api/settings/directory', body).then(normalizeDirectory);
}

export function upsertBrokerCompany(name: string): Promise<DirectoryEntry> {
  return postJson<DirectoryEntry>('/api/settings/directory/broker-companies', { name });
}

export function upsertBrokerContact(body: {
  name: string;
  companyId?: string | null;
  companyName?: string | null;
  email?: string | null;
  phone?: string | null;
}): Promise<BrokerContact> {
  return postJson<BrokerContact>('/api/settings/directory/broker-contacts', body);
}
