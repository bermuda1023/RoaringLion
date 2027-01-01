import type { ProfitBuildUp as ProfitBuildUpModel } from '../types/contracts';
import { fmtPct, moneyIn } from '../utils/format';

export function ProfitBuildUp({
  build,
  currency,
}: {
  build: ProfitBuildUpModel | null | undefined;
  currency?: string;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  if (!build) return null;
  return (
    <div className="panel" data-testid="profit-build-up" style={{ marginTop: 8 }}>
      <div style={{ fontWeight: 650, marginBottom: 6 }}>{build.label}</div>
      <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8 }}>
        Rates apply to fund capital of {fmtMoneyM(build.capitalM, 2)}. A zero line is left out.
      </div>
      <table className="dense-table">
        <tbody>
          {build.lines.map((line) => (
            <tr key={line.key}>
              <td>
                {line.label}
                {line.ratePct != null ? ` (${fmtPct(line.ratePct, 2)})` : ''}
              </td>
              <td className="num">{fmtMoneyM(line.amountM, 2)}</td>
            </tr>
          ))}
          {build.note ? (
            <tr>
              <td colSpan={2}>{build.note}</td>
            </tr>
          ) : null}
          <tr>
            <td>
              <strong>{build.label}</strong>
            </td>
            <td className="num">
              <strong>{fmtMoneyM(build.expectedProfitM, 2)}</strong>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}
