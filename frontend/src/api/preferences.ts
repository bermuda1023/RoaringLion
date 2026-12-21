import { apiUrl } from './client';
import { actorNameHeaders } from '../audit/rememberedName';

/**
 * Database-backed desk preference API (`/api/preferences/{prefKey}`).
 * Replaces browser localStorage/sessionStorage so preferences persist in the backend database.
 */
export async function fetchPreference<T>(prefKey: string): Promise<T | null> {
  try {
    const res = await fetch(apiUrl(`/api/preferences/${encodeURIComponent(prefKey)}`));
    if (!res.ok) return null;
    const body = (await res.json()) as { value?: T | null };
    return body?.value ?? null;
  } catch {
    return null;
  }
}

export async function persistPreference(prefKey: string, value: unknown): Promise<void> {
  try {
    await fetch(apiUrl(`/api/preferences/${encodeURIComponent(prefKey)}`), {
      method: 'PUT',
      headers: actorNameHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ value }),
    });
  } catch {
    // Non-fatal if backend is temporarily unreachable
  }
}

export async function clearPreference(prefKey: string): Promise<void> {
  try {
    await fetch(apiUrl(`/api/preferences/${encodeURIComponent(prefKey)}`), {
      method: 'DELETE',
      headers: actorNameHeaders(),
    });
  } catch {
    // Non-fatal if backend is temporarily unreachable
  }
}
