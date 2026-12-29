import { useEffect, useState } from "react";
import { Button, ErrorBox, Field, Modal } from "../../components/ui";

export const STATUS = {
  in_lavorazione: ["In lavorazione", "gray"],
  attiva: ["Attiva", "blue"],
  ko: ["KO / annullata", "orange"],
  cessata: ["Cessata / stornata", "dark"],
};

export const KIND = { struttura: "Struttura", dipendente: "Dipendente" };

export function monthOptions(back = 12) {
  const out = [];
  const d = new Date();
  d.setDate(15);
  for (let i = 0; i < back; i += 1) {
    out.push(d.toISOString().slice(0, 7));
    d.setMonth(d.getMonth() - 1);
  }
  return out;
}

const MONTHS = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"];
export const monthLabel = (m) => `${MONTHS[Number(m.slice(5, 7)) - 1]} ${m.slice(0, 4)}`;

export const periodLabel = (c) => (c.months?.length > 1 ? `${monthLabel(c.months[0])} – ${monthLabel(c.months[c.months.length - 1])}` : monthLabel(c.month));

export const SERVICES = { F: "Fisso", M: "Mobile", L: "Luce", G: "Gas" };
const ALL = Object.keys(SERVICES);

export function servicesLabel(services) {
  const s = (services || []).join("");
  if (!s || s.length === ALL.length) return "Tutti i servizi";
  return { FM: "Telefonia", LG: "Energia" }[s] || services.map((k) => SERVICES[k]).join(", ");
}

const usable = (tariffs, kind, month) => tariffs
  .filter((t) => t.kind === kind && t.status !== "bozza" && t.valid_from <= month && (!t.valid_to || t.valid_to >= month))
  .sort((a, b) => `${b.valid_from}${b.created_at}`.localeCompare(`${a.valid_from}${a.created_at}`));

/** Per ogni servizio propone la gara (o tabella) più recente valida nel mese. */
export function autoTariffs(tariffs, kind, month) {
  const covered = new Set();
  return usable(tariffs, kind, month).filter((t) => {
    const services = t.services?.length ? t.services : ALL;
    const adds = services.some((s) => !covered.has(s));
    services.forEach((s) => covered.add(s));
    return adds;
  }).map((t) => t.id);
}

/** Gare e tabelle delle strutture da usare per ogni mese. value: {mese: {gare: [id], tables: [id]}} */
export function MonthTariffs({ prefix, months, tariffs, value, onChange }) {
  const toggle = (m, k, id) => {
    const list = value[m][k];
    onChange({ ...value, [m]: { ...value[m], [k]: list.includes(id) ? list.filter((x) => x !== id) : [...list, id] } });
  };
  return (
    <div className="flex flex-col gap-3">
      {months.map((m) => (
        <div key={m} className="grid gap-4 rounded-lg border border-line p-4 lg:grid-cols-2" data-testid={`${prefix}-tariffs-${m}`}>
          {[["gare", "committente", "Gare del committente"], ["tables", "strutture", "Nostre tabelle per le strutture"]].map(([k, kind, label]) => (
            <fieldset key={k} className="flex min-w-0 flex-col gap-2 text-sm">
              <legend className="label mb-2">{label} · {monthLabel(m)}</legend>
              {usable(tariffs, kind, m).map((t) => (
                <label key={t.id} className="flex items-start gap-2">
                  <input type="checkbox" className="mt-0.5 h-4 w-4" data-testid={`${prefix}-${k}-${m}-${t.id}`} checked={value[m][k].includes(t.id)} onChange={() => toggle(m, k, t.id)} />
                  <span>{t.name} <span className="text-muted">({servicesLabel(t.services)})</span></span>
                </label>
              ))}
              {usable(tariffs, kind, m).length === 0 && <span className="text-muted">Nessuna valida in questo mese</span>}
            </fieldset>
          ))}
        </div>
      ))}
    </div>
  );
}

/** Scelta delle colonne del file quando il programma non le riconosce da solo. */
export function MappingModal({ value, onClose, onConfirm, busy }) {
  const [mapping, setMapping] = useState({});
  const [error, setError] = useState("");
  useEffect(() => { if (value) { setMapping(value.mapping || {}); setError(""); } }, [value]);
  if (!value) return null;
  const confirm = () => {
    const missing = (value.required || []).filter((k) => !mapping[k]);
    if (missing.length) {
      setError(`Indica la colonna per: ${missing.map((k) => value.fields[k]).join(", ")}.`);
      return;
    }
    onConfirm(mapping);
  };
  return (
    <Modal open wide onClose={onClose} title={`Colonne del file · ${value.title || ""}`}
      footer={<><Button variant="secondary" onClick={onClose}>Annulla</Button><Button onClick={confirm} loading={busy}>Importa con queste colonne</Button></>}>
      <div className="flex flex-col gap-4">
        <p className="text-sm text-muted">{value.intro || "Il programma non ha riconosciuto tutte le colonne. Indicale una volta: la prossima volta il file di questo formato si legge da solo."}</p>
        <div className="grid gap-3 sm:grid-cols-2">
          {Object.entries(value.fields).map(([k, label]) => (
            <Field key={k} label={`${label}${(value.required || []).includes(k) ? " *" : ""}`} htmlFor={`map-${k}`}>
              <select id={`map-${k}`} className="input" value={mapping[k] || ""} onChange={(e) => setMapping({ ...mapping, [k]: e.target.value || null })}>
                <option value="">— non presente —</option>
                {value.headers.map((h, i) => <option key={`${h}-${i}`} value={h}>{h || `Colonna ${i + 1}`}</option>)}
              </select>
            </Field>
          ))}
        </div>
        {value.sample?.length > 0 && (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="w-full text-xs">
              <thead><tr className="table-head text-left">{value.headers.map((h, i) => <th key={i} className="whitespace-nowrap px-2 py-1.5">{h}</th>)}</tr></thead>
              <tbody>
                {value.sample.map((r, i) => (
                  <tr key={i} className="border-t border-soft">{r.map((c, j) => <td key={j} className="whitespace-nowrap px-2 py-1.5">{c}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <ErrorBox>{error}</ErrorBox>
      </div>
    </Modal>
  );
}
