/**
 * Optional name for business changes. A later sign-in replaces this module only.
 *
 * NOTE (deferred until multi-user login/SSO): Intentionally stored in per-browser
 * `localStorage` rather than the shared database so one workstation does not overwrite
 * another user's audit label prior to authenticated user sessions.
 */

const AUDIT_NAME_KEY = 'kraken.auditName';
const NAME_EVENT = 'kraken-actor-name';
export const ACTOR_NAME_HEADER = 'X-Kraken-Actor-Name';

export function rememberedAuditName(): string {
  try {
    return window.localStorage.getItem(AUDIT_NAME_KEY) ?? '';
  } catch {
    return '';
  }
}

export function rememberAuditName(name: string): void {
  const trimmed = name.trim();
  try {
    if (!trimmed) window.localStorage.removeItem(AUDIT_NAME_KEY);
    else window.localStorage.setItem(AUDIT_NAME_KEY, trimmed);
  } catch {
    // Private browsing can refuse storage. The header still carries this save.
  }
  window.dispatchEvent(new Event(NAME_EVENT));
}

export function subscribeAuditName(onChange: () => void): () => void {
  window.addEventListener(NAME_EVENT, onChange);
  window.addEventListener('storage', onChange);
  return () => {
    window.removeEventListener(NAME_EVENT, onChange);
    window.removeEventListener('storage', onChange);
  };
}

/** The one header every save uses. It is a name, never an address. */
export function actorNameHeaders(base?: HeadersInit): Headers {
  const headers = new Headers(base);
  const name = rememberedAuditName().trim();
  if (name && !headers.has(ACTOR_NAME_HEADER)) headers.set(ACTOR_NAME_HEADER, name);
  return headers;
}
