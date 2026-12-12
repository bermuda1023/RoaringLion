/** Newly minted layer ids: `lyr-{programmeId}-{12 lowercase hex}`. */

const SUFFIX = /^[0-9a-f]{12}$/;

function hexSuffix(): string {
  const bytes = new Uint8Array(6);
  if (globalThis.crypto?.getRandomValues) {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

export function mintLayerId(programmeId: string): string {
  const pid = programmeId.trim();
  if (!pid) throw new Error('A layer id must be linked to a programme id');
  const suffix = hexSuffix();
  if (!SUFFIX.test(suffix)) throw new Error('Could not allocate a unique layer id');
  return `lyr-${pid}-${suffix}`;
}

export function unusedLayerId(programmeId: string, used: Set<string>): string {
  let id = mintLayerId(programmeId);
  while (used.has(id)) id = mintLayerId(programmeId);
  return id;
}
