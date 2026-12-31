// Cells for CSV files built in the browser.
// Same rule as backend/app/services/spreadsheet_safety.py: text a spreadsheet could
// read as a formula gets a leading single quote, and every text cell is quoted so a
// comma, quote or line break in a name cannot add a column or a row.

const FORMULA_LEADS = ['=', '+', '-', '@', '＝', '＋', '－', '＠'];
const CONTROL_LEADS = ['\t', '\r', '\n'];

export function startsLikeFormula(value: string): boolean {
  if (!value) return false;
  if (CONTROL_LEADS.some((lead) => value.startsWith(lead))) return true;
  const trimmed = value.trimStart();
  return FORMULA_LEADS.some((lead) => trimmed.startsWith(lead));
}

/** A text cell: formula-guarded and always quoted. Use for any name, id or label. */
export function csvTextCell(value: unknown): string {
  const text = value == null ? '' : String(value);
  const guarded = startsLikeFormula(text) ? `'${text}` : text;
  return `"${guarded.replace(/"/g, '""')}"`;
}

/** Join rows of ready-made cells into CSV text. */
export function csvJoin(rows: string[][]): string {
  return rows.map((row) => row.join(',')).join('\n');
}
