import { Button } from "../../components/ui";
import { eur } from "../../lib/format";
import { SERVICES } from "./shared";

const MNP = { si: "MNP", no: "NO MNP" };
const cell = "py-2 pr-3";

/** Tabella di lettura: offerte sulle righe, soglie sulle colonne. */
export function TariffView({ tariff }) {
  const { rows, kind } = tariff;
  const mins = [...new Set(rows.flatMap((r) => r.tiers.map((t) => t.min)))].sort((a, b) => a - b);
  const base = rows.some((r) => r.base_cents);
  const m6 = rows.some((r) => r.m6_cents);
  const unit = tariff.count_what === "shp" ? " SHP" : "";
  return (
    <div className="mt-2 overflow-x-auto">
      <table className="text-sm">
        <thead><tr className="table-head text-left">
          <th className={`${cell} min-w-[180px]`}>Offerta</th>
          {(base || kind === "base") && <th className={`${cell} text-right`}>Base</th>}
          {mins.map((m) => <th key={m} className={`${cell} whitespace-nowrap text-right`}>{mins.length === 1 && m === 0 ? "Importo" : `da ${m}${unit}`}</th>)}
          {m6 && <th className={`${cell} text-right`}>M+6</th>}
        </tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t border-soft">
              <td className={cell}>{r.offer || "Tutte le offerte"}<span className="text-xs text-muted"> {[SERVICES[r.service], MNP[r.mnp]].filter(Boolean).join(" · ")}</span></td>
              {(base || kind === "base") && <td className={`${cell} num text-right`}>{eur(r.base_cents)}</td>}
              {mins.map((m) => { const t = r.tiers.find((x) => x.min === m); return <td key={m} className={`${cell} num text-right`}>{t ? eur(t.amount_cents) : "—"}</td>; })}
              {m6 && <td className={`${cell} num text-right`}>{r.m6_cents ? eur(r.m6_cents) : "—"}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Tabella modificabile. value: {mins: [testo], rows: [{offer, service, mnp, base, m6, amounts: [testo]}]} */
export function TariffGrid({ kind, services, withBase, value, onChange }) {
  const { mins, rows } = value;
  const tiers = kind !== "base";
  const setRow = (i, patch) => onChange({ mins, rows: rows.map((r, n) => (n === i ? { ...r, ...patch } : r)) });
  const setMin = (j, v) => onChange({ rows, mins: mins.map((m, n) => (n === j ? v : m)) });
  const dropTier = (j) => onChange({ mins: mins.filter((_, n) => n !== j), rows: rows.map((r) => ({ ...r, amounts: r.amounts.filter((_, n) => n !== j) })) });
  const add = () => onChange({ mins, rows: [...rows, { offer: "", service: services.length === 1 ? services[0] : "", mnp: "", base: "", m6: "", amounts: mins.map(() => "") }] });
  const money = (props) => <input inputMode="decimal" className="input w-24 text-right" {...props} />;
  return (
    <div className="flex flex-col gap-3">
      <div className="overflow-x-auto pb-2">
        <table className="text-sm">
          <thead><tr className="table-head text-left align-bottom">
            <th className="pb-2 pr-2">Offerta</th><th className="pb-2 pr-2">Servizio</th><th className="pb-2 pr-2">MNP</th>
            {withBase && <th className="pb-2 pr-2">Base €</th>}
            {tiers && mins.map((m, j) => (
              <th key={j} className="pb-2 pr-2">
                <span className="flex items-center justify-between">Da <button type="button" aria-label={`Togli la soglia ${m}`} className="px-1 text-warn-text" onClick={() => dropTier(j)}>✕</button></span>
                <input data-testid={`tariff-min-${j}`} aria-label={`Soglia ${j + 1}`} inputMode="numeric" className="input w-24 text-right" value={m} onChange={(e) => setMin(j, e.target.value)} />
              </th>
            ))}
            {tiers && <th className="pb-2 pr-2">M+6 €</th>}<th />
          </tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td className="pb-2 pr-2"><input data-testid={`tariff-offer-${i}`} aria-label="Offerta" placeholder="Tutte" className="input w-56" value={r.offer} onChange={(e) => setRow(i, { offer: e.target.value })} /></td>
                <td className="pb-2 pr-2">
                  <select data-testid={`tariff-row-service-${i}`} aria-label="Servizio" className="input w-28" value={r.service} onChange={(e) => setRow(i, { service: e.target.value })}>
                    <option value="">Tutti</option>{services.map((k) => <option key={k} value={k}>{SERVICES[k]}</option>)}
                  </select>
                </td>
                <td className="pb-2 pr-2">
                  <select data-testid={`tariff-row-mnp-${i}`} aria-label="Portabilità" className="input w-28" value={r.mnp} onChange={(e) => setRow(i, { mnp: e.target.value })}>
                    <option value="">Tutte</option>{Object.entries(MNP).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                  </select>
                </td>
                {withBase && <td className="pb-2 pr-2">{money({ "data-testid": `tariff-base-${i}`, "aria-label": "Compenso base", value: r.base, onChange: (e) => setRow(i, { base: e.target.value }) })}</td>}
                {tiers && mins.map((_, j) => <td key={j} className="pb-2 pr-2">{money({ "data-testid": `tariff-amount-${i}-${j}`, "aria-label": `Importo soglia ${j + 1}`, value: r.amounts[j], onChange: (e) => setRow(i, { amounts: r.amounts.map((a, n) => (n === j ? e.target.value : a)) }) })}</td>)}
                {tiers && <td className="pb-2 pr-2">{money({ "data-testid": `tariff-m6-${i}`, "aria-label": "Quota M+6", value: r.m6, onChange: (e) => setRow(i, { m6: e.target.value }) })}</td>}
                <td className="pb-2">{rows.length > 1 && <Button variant="ghost" className="px-2 text-warn-text" aria-label="Togli offerta" onClick={() => onChange({ mins, rows: rows.filter((_, n) => n !== i) })}>✕</Button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" data-testid="tariff-add-row" onClick={add}>Aggiungi offerta</Button>
        {tiers && <Button variant="secondary" data-testid="tariff-add-tier" onClick={() => onChange({ mins: [...mins, ""], rows: rows.map((r) => ({ ...r, amounts: [...r.amounts, ""] })) })}>Aggiungi soglia</Button>}
      </div>
    </div>
  );
}
