const AUDIT_NAME_KEY = 'kraken.auditName';

export function rememberedAuditName(): string {
  try {
    return window.localStorage.getItem(AUDIT_NAME_KEY) ?? '';
  } catch {
    return '';
  }
}

export function rememberAuditName(name: string): void {
  const trimmed = name.trim();
  if (!trimmed) return;
  try {
    window.localStorage.setItem(AUDIT_NAME_KEY, trimmed);
  } catch {
    // Private browsing can refuse storage. The name still goes with this save.
  }
}
