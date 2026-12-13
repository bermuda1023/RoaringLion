export const SECTION_KEYS = [
  'EXECUTIVE_SUMMARY',
  'EXPOSURE_TIV',
  'STRUCTURE_PRICING',
  'LOSS_EXPERIENCE',
  'KEY_TERMS',
  'LINE_SIZING',
] as const;

export type SectionKey = (typeof SECTION_KEYS)[number];

export type SectionMode = 'OFF' | 'ON_NEW_FILES';

export type NoteCategory = 'UNDERWRITING' | 'MODELING' | 'PRICING' | 'CLAIMS';

export const SECTIONS: readonly { key: SectionKey; label: string; category: NoteCategory; savesAs: string }[] = [
  { key: 'EXECUTIVE_SUMMARY', label: 'Executive summary', category: 'UNDERWRITING', savesAs: 'Accept adds an underwriting note.' },
  { key: 'EXPOSURE_TIV', label: 'Exposure and TIV', category: 'MODELING', savesAs: 'Accept adds a modeling note.' },
  { key: 'STRUCTURE_PRICING', label: 'Structure and pricing', category: 'PRICING', savesAs: 'Accept adds a pricing note.' },
  { key: 'LOSS_EXPERIENCE', label: 'Loss experience', category: 'CLAIMS', savesAs: 'Accept adds a claims note.' },
  { key: 'KEY_TERMS', label: 'Key terms', category: 'UNDERWRITING', savesAs: 'Accept adds an underwriting note.' },
  { key: 'LINE_SIZING', label: 'Line sizing', category: 'UNDERWRITING', savesAs: 'Accept adds an underwriting note.' },
];

export const SECTION_BY_KEY: Record<SectionKey, (typeof SECTIONS)[number]> = Object.fromEntries(
  SECTIONS.map((section) => [section.key, section]),
) as Record<SectionKey, (typeof SECTIONS)[number]>;

export function isSectionKey(value: string): value is SectionKey {
  return (SECTION_KEYS as readonly string[]).includes(value);
}

export function completeSectionModes(
  partial: Partial<Record<SectionKey, string>> | null | undefined,
): Record<SectionKey, SectionMode> {
  const modes = {} as Record<SectionKey, SectionMode>;
  for (const key of SECTION_KEYS) {
    const value = partial?.[key];
    modes[key] = value === 'ON_NEW_FILES' || value === 'MANUAL' || value === 'DRAFT_ON_RENEWAL' ? 'ON_NEW_FILES' : 'OFF';
  }
  return modes;
}

export function instructionsAfterEdit(
  current: Record<string, string>,
  section: SectionKey,
  value: string,
): Record<string, string> {
  const next: Record<string, string> = {};
  for (const [key, text] of Object.entries(current)) {
    if (!isSectionKey(key)) continue;
    const trimmed = text.trim();
    if (trimmed) next[key] = trimmed;
  }
  const trimmed = value.trim();
  if (trimmed) next[section] = trimmed;
  else delete next[section];
  return next;
}
