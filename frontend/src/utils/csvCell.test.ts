import { describe, expect, it } from 'vitest';
import { csvJoin, csvTextCell, startsLikeFormula } from './csvCell';

describe('csvTextCell', () => {
  it('leaves an ordinary name as quoted text', () => {
    expect(csvTextCell('Florida Wind 2027')).toBe('"Florida Wind 2027"');
    expect(csvTextCell("O'Brien Re")).toBe('"O\'Brien Re"');
  });

  it.each(['=1+1', '+44 zone', '-5% band', '@SUM(A1)', '  =HYPERLINK("http://x")', '\t=1', '\r=1', '＝1'])(
    'puts a single quote in front of %j so a spreadsheet reads it as text',
    (value) => {
      expect(startsLikeFormula(value)).toBe(true);
      const cell = csvTextCell(value);
      expect(cell.startsWith('"\'')).toBe(true);
      expect(cell.endsWith('"')).toBe(true);
    },
  );

  it('doubles quotes and keeps a comma or line break inside one cell', () => {
    expect(csvTextCell('=HYPERLINK("http://evil.example","click")')).toBe(
      '"\'=HYPERLINK(""http://evil.example"",""click"")"',
    );
    expect(csvTextCell('a,b')).toBe('"a,b"');
    expect(csvTextCell('line one\nline two')).toBe('"line one\nline two"');
  });

  it('writes an empty quoted cell for null and undefined', () => {
    expect(csvTextCell(null)).toBe('""');
    expect(csvTextCell(undefined)).toBe('""');
  });

  it('a hostile office name cannot add a column', () => {
    const csv = csvJoin([[csvTextCell('prog-1'), csvTextCell('=1+1,injected-column'), '12.5']]);
    expect(csv).toBe('"prog-1","\'=1+1,injected-column",12.5');
  });
});
