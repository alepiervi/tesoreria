import { useEffect, useState } from "react";
import { Badge, Button, Card, Empty, Field, Loading, Notice, Stat, useToast } from "../../components/ui";
import { api, blobErrorMessage, downloadFile, errorMessage } from "../../lib/api";
import { eur } from "../../lib/format";
import { MonthTariffs, SERVICES, monthLabel, periodLabel } from "./shared";

const STATE = { pagata: ["Pagata", "blue"], non_pagata: ["Non pagata", "orange"], non_attesa: ["Non attiva nel Daily", "gray"], solo_master: ["Solo in Rendicontazione", "dark"], m6: ["Quota M+6", "blue"] };
const VIEWS = [["differenze", "Differenze di importo", "different"], ["non_pagate", "Non pagate", "unpaid"], ["solo_master", "Solo in Rendicontazione", "only_master"],
  ["verificare", "Da verificare", "to_verify"], ["pagate", "Pagate", "paid"], ["m6", "Quote M+6", "m6"], ["tutte", "Tutte", null]];
const money = (v) => (v === null || v === undefined ? "—" : eur(v));

export default function CheckResult({ check, tariffs, canEdit, onChange, onDeleted }) {
  const toast = useToast();
  const [structure, setStructure] = useState("");
  const s = check.summary;
  const download = async (params) => {
    try {
      await downloadFile(`/commission-checks/${check.id}/export`, params, `controllo_${check.month}`);
    } catch (e) {
      toast(await blobErrorMessage(e), "orange");
    }
  };
  const remove = async () => {
    if (!window.confirm("Eliminare questo controllo?")) return;
    try {
      await api.delete(`/commission-checks/${check.id}`);
      onDeleted();
    } catch (e) {
      toast(errorMessage(e), "orange");
    }
  };
  return (
    <>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(180px,1fr))] gap-4" data-testid="check-summary">
        <Stat label="Attivazioni pagate" value={String(s.paid)} sub={`Rendicontazione: ${eur(s.paid_cents)}`} />
        <Stat label="Non pagate" value={String(s.unpaid)} tone={s.unpaid ? "warn" : undefined} sub={check.has_gara ? `Mancano ${eur(s.missing_cents)}` : "Nel Daily, senza pagamento"} />
        <Stat label="Pagate con differenze" value={check.has_gara ? String(s.different) : "—"} tone={s.different ? "warn" : undefined} sub={check.has_gara ? `Saldo ${eur(s.diff_cents)} rispetto al previsto` : "Nessuna gara scelta"} />
        <Stat label="Da dare alle strutture" value={money(s.payout_cents)} sub={check.has_table ? periodLabel(check) : "Nessuna tabella scelta"} />
      </div>
      {s.no_structure > 0 && <Notice tone="orange">{s.no_structure} attivazioni pagate non hanno una struttura certa: non entrano in nessun file. Le trovi in «Da verificare».</Notice>}
      {check.stats.master_skipped + check.stats.daily_skipped > 0 && (
        <Notice>Righe senza codice cliente, non considerate: {check.stats.master_skipped} nella Rendicontazione, {check.stats.daily_skipped} nel Daily.</Notice>
      )}
      {s.no_sale_date > 0 && <Notice>{s.no_sale_date} righe del Daily non hanno la data di inserimento: per scegliere gara e soglia ho usato la data di attivazione o il mese di pagamento.</Notice>}
      {check.stats.outside > 0 && <Notice>{check.stats.outside} righe della Rendicontazione sono di mesi fuori dal periodo scelto e non sono state considerate.</Notice>}
      {check.stats.ignored_sheets?.length > 0 && <Notice>Fogli non letti perché non sono F_1, M_1, L_1 o G_1: {check.stats.ignored_sheets.join("; ")}.</Notice>}
      <MasterFile check={check} onDownload={download} />
      <Structures check={check} onDownload={download} onOpen={setStructure} />
      <Rows check={check} structure={structure} setStructure={setStructure} />
      <Card title="Altre azioni" subtitle={`${periodLabel(check)} · ${[check.master_file, check.daily_file, check.production_file].filter(Boolean).join(", ")} · produzione totale pagata: ${s.production}`}>
        <div className="flex flex-wrap items-end gap-3">
          <Button variant="secondary" data-testid="check-export-report" onClick={() => download({ what: "differenze" })}>Scarica il rapporto differenze</Button>
          {canEdit && <Button variant="danger" data-testid="check-delete" onClick={remove}>Elimina controllo</Button>}
        </div>
        {canEdit && <Recalculate check={check} tariffs={tariffs} onChange={onChange} />}
      </Card>
    </>
  );
}

function Recalculate({ check, tariffs, onChange }) {
  const toast = useToast();
  const existing = (id) => (tariffs.some((t) => t.id === id));
  const [value, setValue] = useState(() => Object.fromEntries(check.months.map((m) => [m, {
    gare: check.tariffs[m].gare.map((t) => t.id).filter(existing), tables: check.tariffs[m].tables.map((t) => t.id).filter(existing),
  }])));
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      const r = await api.post(`/commission-checks/${check.id}/recalculate`, { tariffs: value });
      toast("Controllo ricalcolato");
      onChange(r.data);
    } catch (e) {
      toast(errorMessage(e), "orange");
      setBusy(false);
    }
  };
  return (
    <div className="mt-5 flex flex-col items-stretch gap-3 border-t border-soft pt-4">
      <MonthTariffs prefix="recalc" months={check.months} tariffs={tariffs} value={value} onChange={setValue} />
      <Button variant="secondary" className="self-start" data-testid="check-recalculate" loading={busy} onClick={run}>Ricalcola con soglie e gruppi attuali</Button>
    </div>
  );
}

function MasterFile({ check, onDownload }) {
  const [busy, setBusy] = useState(false);
  const available = check.master_files?.length > 0;
  const run = async () => {
    setBusy(true);
    await onDownload({ what: "rendicontazione" });
    setBusy(false);
  };
  return (
    <Card title="Rendicontazione con le strutture" subtitle="Un file unico: la Rendicontazione del committente con in più la colonna Struttura, abbinata dal Daily. Contiene gli importi del committente: è per uso interno."
      actions={<Button data-testid="check-export-master" disabled={!available} loading={busy} onClick={run}>Scarica il file unico (Excel)</Button>}>
      <p className="text-sm text-muted" data-testid="check-master-note">{available
        ? "Le righe senza una struttura certa sono evidenziate in arancione, con il motivo."
        : "Per questo controllo il file originale non è stato conservato: ripeti il controllo per ottenerlo."}</p>
    </Card>
  );
}

function Structures({ check, onDownload, onOpen }) {
  return (
    <Card padded={false} title="Strutture" subtitle="Ogni file contiene solo le attivazioni pagate e il compenso della struttura, mai gli importi del committente"
      actions={<Button data-testid="check-export-all" disabled={!check.structures.some((x) => x.paid || x.m6)} onClick={() => onDownload({})}>Scarica tutti i file (ZIP)</Button>}>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[860px] text-sm">
          <thead><tr className="table-head text-left">
            <th className="px-5 py-3">Struttura</th><th className="py-3 pr-3 text-right">Pagate</th><th className="py-3 pr-3 text-right">Non pagate</th>
            <th className="py-3 pr-3 text-right">Differenze</th><th className="py-3 pr-3 text-right">Produzione per la soglia</th><th className="py-3 pr-3 text-right">Compenso</th><th className="py-3 pr-5" />
          </tr></thead>
          <tbody>
            {check.structures.map((s) => (
              <tr key={s.key} className="border-b border-soft" data-testid={`check-structure-${s.key.replace(/\s/g, "-")}`}>
                <td className="px-5 py-2.5"><button type="button" className="text-left font-semibold hover:underline" onClick={() => onOpen(s.key)}>{s.name}</button>
                  {" "}{s.group && <Badge tone="blue" className="ml-2">{s.group}</Badge>}
                  {s.without_amount > 0 && <span className="block text-xs text-warn-text">{s.without_amount} attivazioni senza compenso: il motivo è in «Da verificare»</span>}</td>
                <td className="num py-2.5 pr-3 text-right">{s.paid}</td><td className="num py-2.5 pr-3 text-right">{s.unpaid}</td>
                <td className="num py-2.5 pr-3 text-right">{check.has_gara ? s.different : "—"}</td><td className="num py-2.5 pr-3 text-right">{check.production_file || check.months.length > 1 || s.parts.length > 1 ? s.parts.map((m) => (
                  <span key={`${m.month}-${m.label}`} className="block whitespace-nowrap text-xs">{[m.label, (check.production_file || check.months.length > 1) && monthLabel(m.month)].filter(Boolean).join(" · ") || "Senza tabella"}: <b>{m.production}</b>{m.payout_cents !== null && ` · ${eur(m.payout_cents)}`}</span>
                )) : s.production}</td>
                <td className="num py-2.5 pr-3 text-right font-semibold">{money(s.payout_cents)}</td>
                <td className="py-2.5 pr-5 text-right"><Button variant="secondary" className="min-h-[36px]" disabled={!s.paid && !s.m6} onClick={() => onDownload({ structure: s.key })}>Excel</Button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Rows({ check, structure, setStructure }) {
  const [view, setView] = useState(check.summary.different ? "differenze" : check.summary.unpaid ? "non_pagate" : "tutte");
  const [month, setMonth] = useState("");
  const [service, setService] = useState("");
  const [q, setQ] = useState("");
  const [limit, setLimit] = useState(100);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    const t = setTimeout(() => {
      api.get(`/commission-checks/${check.id}/rows`, { params: { view, limit, structure: structure || undefined, month: month || undefined, service: service || undefined, q: q || undefined } })
        .then((r) => { if (live) { setData(r.data); setError(""); } }).catch((e) => live && setError(errorMessage(e)));
    }, 250);
    return () => { live = false; clearTimeout(t); };
  }, [check.id, view, q, limit, structure, month, service]);
  return (
    <Card padded={false} title="Dettaglio attivazioni">
      <div className="flex flex-wrap items-end gap-3 px-5">
        <Field label="Mostra" htmlFor="cr-view">
          <select id="cr-view" data-testid="check-view-select" className="input" value={view} onChange={(e) => { setView(e.target.value); setLimit(100); }}>
            {VIEWS.map(([k, label, n]) => <option key={k} value={k}>{label}{n ? ` (${check.summary[n] ?? 0})` : ""}</option>)}
          </select>
        </Field>
        <Field label="Struttura" htmlFor="cr-structure">
          <select id="cr-structure" data-testid="check-structure-select" className="input" value={structure} onChange={(e) => setStructure(e.target.value)}>
            <option value="">Tutte</option>
            {check.structures.map((s) => <option key={s.key} value={s.key}>{s.name}</option>)}
          </select>
        </Field>
        {check.months.length > 1 && (
          <Field label="Mese" htmlFor="cr-month">
            <select id="cr-month" data-testid="check-rows-month" className="input" value={month} onChange={(e) => setMonth(e.target.value)}>
              <option value="">Tutti</option>
              {check.months.map((m) => <option key={m} value={m}>{monthLabel(m)}</option>)}
            </select>
          </Field>
        )}
        <Field label="Servizio" htmlFor="cr-service">
          <select id="cr-service" data-testid="check-rows-service" className="input" value={service} onChange={(e) => setService(e.target.value)}>
            <option value="">Tutti</option>
            {Object.entries(SERVICES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </Field>
        <Field label="Cerca" htmlFor="cr-q"><input id="cr-q" data-testid="check-search" className="input" placeholder="Customer no, cliente, offerta" value={q} onChange={(e) => setQ(e.target.value)} /></Field>
        {data && <span className="pb-3 text-xs text-muted">{data.total} righe</span>}
      </div>
      {error && <div className="p-5"><Notice tone="orange">{error}</Notice></div>}
      {!data ? !error && <Loading /> : data.items.length === 0 ? <Empty title="Nessuna attivazione con questi filtri" /> : (
        <div className="mt-4 overflow-x-auto">
          <table className="w-full min-w-[1060px] text-sm" data-testid="check-rows">
            <thead><tr className="table-head text-left">
              <th className="px-5 py-3">Cliente</th><th className="py-3 pr-3">Struttura e offerta</th><th className="py-3 pr-3">Esito</th>
              <th className="py-3 pr-3 text-right">Base</th><th className="py-3 pr-3 text-right">Obiettivo</th><th className="py-3 pr-3 text-right">Totale pagato</th><th className="py-3 pr-5 text-right">Differenza</th>
            </tr></thead>
            <tbody>
              {data.items.map((r) => (
                <tr key={r.n} className="border-b border-soft align-top">
                  <td className="px-5 py-3"><b>{r.name || r.customer_no}</b><span className="block text-xs text-muted">{r.customer_no}</span></td>
                  <td className="py-3 pr-3">{r.structure || r.structures.join(", ") || "—"}<span className="block text-xs text-muted">{[SERVICES[r.service], r.offer, r.gara, r.sale_month && `inserita ${monthLabel(r.sale_month)}`].filter(Boolean).join(" · ")}</span></td>
                  <td className="py-3 pr-3"><Badge tone={STATE[r.status][1]}>{STATE[r.status][0]}</Badge>
                    {check.months.length > 1 && r.pay_month && <span className="mt-1 block text-xs text-muted">pagata in {monthLabel(r.pay_month)}</span>}
                    {r.issues.map((i) => <span key={i} className="mt-1 block max-w-[300px] text-xs text-warn-text">{i}</span>)}</td>
                  <Paid value={r.base} expected={r.expected_base} /><Paid value={r.objective} expected={r.expected_objective} />
                  <td className="num py-3 pr-3 text-right font-semibold">{eur(r.paid_cents)}{r.other !== 0 && <span className="block text-xs font-normal text-muted">di cui altro {eur(r.other)}</span>}</td>
                  <td className={`num py-3 pr-5 text-right font-semibold ${r.diff_cents < 0 ? "text-warn-amount" : ""}`}>{money(r.diff_cents)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.total > data.items.length && limit < 2000 && (
        <div className="border-t border-soft px-5 py-3 text-center"><Button variant="secondary" onClick={() => setLimit((l) => Math.min(l + 200, 2000))}>Mostra altre</Button></div>
      )}
    </Card>
  );
}

function Paid({ value, expected }) {
  return (
    <td className="num py-3 pr-3 text-right">{eur(value)}{expected !== null && expected !== undefined && <span className="block text-xs text-muted">previsto {eur(expected)}</span>}</td>
  );
}
