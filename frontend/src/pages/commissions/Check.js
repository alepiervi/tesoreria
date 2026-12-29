import { useCallback, useEffect, useState } from "react";
import CompanyPicker, { usePageCompany } from "../../components/CompanyPicker";
import { Button, Card, Empty, ErrorBox, Field, Loading, Notice, PageHeader, Tabs, useToast } from "../../components/ui";
import { api, errorMessage } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { fmtDateTime } from "../../lib/format";
import CheckResult from "./CheckResult";
import CheckRules from "./CheckRules";
import { MappingModal, MonthTariffs, autoTariffs, monthLabel, monthOptions, periodLabel } from "./shared";

const FILES = { master: "Rendicontazione", daily: "Daily", production: "Produzione lorda" };
const FILE_LABELS = {
  master: ["Rendicontazione (file master)", "Puoi scegliere più file insieme"],
  daily: ["Daily (il nostro file)", "Comprendi anche i mesi in cui i contratti sono stati inseriti: servono per le soglie del committente"],
  production: ["Produzione lorda", "Conteggi per le soglie delle strutture, nel mese in cui i contratti sono stati inseriti"],
};

export default function CommissionCheck() {
  const [company, setCompany] = usePageCompany("view_commissions");
  const [tab, setTab] = useState("controllo");
  if (!company) return <Empty title="Nessuna azienda con accesso alle provvigioni" />;
  return (
    <>
      <PageHeader title="Controllo incrociato" subtitle="Rendicontazione del committente contro il nostro Daily: attivazioni pagate, mancanti e differenze"
        actions={<CompanyPicker value={company.id} onChange={setCompany} permission="view_commissions" />} />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "controllo", label: "Controllo" }, { id: "regole", label: "Gare, soglie e gruppi" }]} />
      <Body key={company.id} company={company} tab={tab} goToRules={() => setTab("regole")} />
    </>
  );
}

function Body({ company, tab, goToRules }) {
  const { can } = useAuth();
  const canEdit = can(company.id, "manage_commissions");
  const [setup, setSetup] = useState(null);
  const [checks, setChecks] = useState([]);
  const [check, setCheck] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [s, c] = await Promise.all([api.get(`/companies/${company.id}/commission-check-setup`), api.get(`/companies/${company.id}/commission-checks`)]);
      setSetup(s.data);
      setChecks(c.data);
      setError("");
      return c.data;
    } catch (e) {
      setError(errorMessage(e));
      return [];
    }
  }, [company.id]);
  const open = useCallback(async (id) => {
    try {
      setCheck(id ? (await api.get(`/commission-checks/${id}`)).data : null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);
  useEffect(() => { load().then((list) => open(list[0]?.id)); }, [load, open]);

  if (!setup) return error ? <ErrorBox>{error}</ErrorBox> : <Loading />;
  if (tab === "regole") return <CheckRules company={company} setup={setup} canEdit={canEdit} onChanged={load} />;
  return (
    <>
      <ErrorBox>{error}</ErrorBox>
      {canEdit && <NewCheck company={company} setup={setup} goToRules={goToRules} onDone={(c) => { setCheck(c); load(); }} />}
      {checks.length > 0 && (
        <Field label="Controlli salvati" htmlFor="check-history">
          <select id="check-history" data-testid="check-history-select" className="input w-full max-w-xl" value={check?.id || ""} onChange={(e) => open(e.target.value)}>
            {checks.map((c) => <option key={c.id} value={c.id}>{periodLabel(c)} · {fmtDateTime(c.at)} · {c.master_file}</option>)}
          </select>
        </Field>
      )}
      {check ? (
        <CheckResult key={`${check.id}-${check.version}`} check={check} tariffs={setup.tariffs} canEdit={canEdit} onChange={setCheck}
          onDeleted={() => load().then((list) => open(list[0]?.id))} />
      ) : <Card><Empty title="Nessun controllo salvato" text="Carica la Rendicontazione e il Daily per vedere quali attivazioni sono state pagate." /></Card>}
    </>
  );
}

function NewCheck({ company, setup, goToRules, onDone }) {
  const toast = useToast();
  const options = monthOptions(24);
  const [from, setFrom] = useState(options[0]);
  const [to, setTo] = useState(options[0]);
  const [files, setFiles] = useState({ master: [], daily: [], production: [] });
  const [fileMonths, setFileMonths] = useState({});
  const [productionMonths, setProductionMonths] = useState({});
  const [chosen, setChosen] = useState({});
  const [review, setReview] = useState(false);
  const [maps, setMaps] = useState({});
  const [mapping, setMapping] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const drafts = setup.tariffs.filter((t) => t.status === "bozza").length;
  const months = options.filter((m) => m >= from && m <= to).reverse();
  const tariffs = Object.fromEntries(months.map((m) => [m, {
    gare: autoTariffs(setup.tariffs, "committente", m), tables: autoTariffs(setup.tariffs, "strutture", m), ...chosen[m],
  }]));
  const monthOf = (i) => {
    const m = fileMonths[i] ?? (months.length === 1 ? months[0] : "");
    return months.includes(m) ? m : "";
  };
  const without = (k) => months.filter((m) => !tariffs[m][k].length).map(monthLabel).join(", ");

  const changeFrom = (m) => { setFrom(m); if (to < m) setTo(m); setFileMonths({}); };
  const changeTo = (m) => { setTo(m); if (from > m) setFrom(m); setFileMonths({}); };
  const changeFiles = (k, list) => { setFiles({ ...files, [k]: list }); setMaps({}); if (k === "master") setFileMonths({}); if (k === "production") setProductionMonths({}); };

  const run = async (currentMaps) => {
    const fd = new FormData();
    fd.append("month_from", from);
    fd.append("month_to", to);
    Object.entries(files).forEach(([k, list]) => list.forEach((f) => fd.append(k, f)));
    fd.append("options", JSON.stringify({ master_months: files.master.map((_, i) => monthOf(i) || null), production_months: files.production.map((_, i) => productionMonths[i] || null), tariffs, mappings: currentMaps, review }));
    setBusy(true);
    setError("");
    try {
      const r = await api.post(`/companies/${company.id}/commission-checks`, fd);
      if (r.data.needs_mapping) {
        setMapping({ ...r.data, title: [FILES[r.data.which], r.data.filename, r.data.sheet && `foglio ${r.data.sheet}`].filter(Boolean).join(" · "),
          intro: r.data.missing.length ? undefined : "Controlla che ogni dato sia letto dalla colonna giusta. La scelta resta memorizzata per i prossimi file." });
      } else {
        setMapping(null);
        setMaps({});
        setReview(false);
        toast("Controllo completato");
        onDone(r.data);
      }
    } catch (e) {
      setMapping(null);
      setMaps({});
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const confirm = (m) => {
    const next = { ...maps, [mapping.key]: { ...maps[mapping.key], [mapping.service]: m } };
    setMaps(next);
    run(next);
  };

  return (
    <Card title="Nuovo controllo" subtitle="Scegli uno o più mesi e carica i file: vengono abbinati per codice cliente / Customer no. I fogli F_1, M_1, L_1 e G_1 vengono letti come fisso, mobile, luce e gas.">
      <div className="grid gap-4 lg:grid-cols-2">
        {[["from", "Dal mese", from, changeFrom], ["to", "Al mese", to, changeTo]].map(([k, label, value, change]) => (
          <Field key={k} label={label} htmlFor={`check-month-${k}`}>
            <select id={`check-month-${k}`} data-testid={`check-month-${k}`} className="input" value={value} onChange={(e) => change(e.target.value)}>
              {options.map((m) => <option key={m} value={m}>{monthLabel(m)}</option>)}
            </select>
          </Field>
        ))}
        {Object.keys(FILES).map((k) => (
          <Field key={k} label={FILE_LABELS[k][0]} htmlFor={`file-${k}`} hint={FILE_LABELS[k][1]}>
            <input id={`file-${k}`} data-testid={`check-${k}-file`} type="file" multiple accept=".xlsx,.xlsm,.xls,.csv" className="input py-2"
              onChange={(e) => changeFiles(k, Array.from(e.target.files || []))} />
          </Field>
        ))}
      </div>
      <div className="mt-4 flex flex-col gap-4">
        {files.master.length > 0 && (months.length > 1 || files.master.length > 1) && (
          <div className="flex flex-col gap-3 rounded-lg border border-line p-4">
            <p className="text-sm text-muted">In quale mese sono stati pagati gli importi di ogni Rendicontazione? Se un file contiene più mesi, lascia «Lo dice il file».</p>
            {files.master.map((f, i) => (
              <Field key={`${f.name}-${i}`} label={f.name} htmlFor={`master-month-${i}`}>
                <select id={`master-month-${i}`} data-testid={`check-master-month-${i}`} className="input w-full max-w-sm" value={monthOf(i)} onChange={(e) => setFileMonths({ ...fileMonths, [i]: e.target.value })}>
                  <option value="">Lo dice il file (colonna del mese)</option>
                  {months.map((m) => <option key={m} value={m}>{monthLabel(m)}</option>)}
                </select>
              </Field>
            ))}
          </div>
        )}
        {files.production.map((f, i) => (
          <Field key={`${f.name}-${i}`} label={`Mese di inserimento · ${f.name}`} htmlFor={`production-month-${i}`}>
            <select id={`production-month-${i}`} data-testid={`check-production-month-${i}`} className="input w-full max-w-sm" value={productionMonths[i] || ""} onChange={(e) => setProductionMonths({ ...productionMonths, [i]: e.target.value })}>
              <option value="">Lo dice il file (colonna della data)</option>
              {options.map((m) => <option key={m} value={m}>{monthLabel(m)}</option>)}
            </select>
          </Field>
        ))}
        <MonthTariffs prefix="check" months={months} tariffs={setup.tariffs} value={tariffs} onChange={setChosen} />
        <p className="text-sm text-muted">I mesi qui sopra sono quelli del pagamento. Se un contratto è stato inserito in un mese precedente, il sistema usa da solo le gare confermate di quel mese.</p>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" data-testid="check-review-columns" className="h-4 w-4" checked={review} onChange={(e) => setReview(e.target.checked)} /> Fammi controllare le colonne prima
        </label>
        {drafts > 0 && <Notice tone="orange">Gare lette dal PDF e ancora da confermare: {drafts}. <button type="button" data-testid="check-go-drafts" className="font-semibold underline" onClick={goToRules}>Confermale qui</button></Notice>}
        {!setup.tariffs.some((t) => t.kind === "base") && <Notice tone="orange">Manca la tabella dei compensi base: il compenso base non verrà controllato. <button type="button" className="font-semibold underline" onClick={goToRules}>Inseriscila qui</button></Notice>}
        {files.master.length > 0 && !files.production.length && <Notice tone="orange">Senza la Produzione lorda le soglie delle strutture si contano sulle attivazioni pagate e quelle sugli SHP non si calcolano.</Notice>}
        {(without("gare") || without("tables")) && (
          <Notice tone="orange">
            {without("gare") && `Senza gare del committente (${without("gare")}) vedi chi è stato pagato, ma non le differenze di importo. `}
            {without("tables") && `Senza le nostre gare per le strutture (${without("tables")}) il compenso delle strutture non si calcola. `}
            <button type="button" data-testid="check-go-rules" className="font-semibold underline" onClick={goToRules}>Inseriscile qui</button>
          </Notice>
        )}
        <ErrorBox>{months.length > 12 ? "Puoi controllare al massimo 12 mesi alla volta." : error}</ErrorBox>
        <Button data-testid="check-run-button" className="self-start" loading={busy} disabled={!files.master.length || !files.daily.length || months.length > 12} onClick={() => run({})}>Avvia il controllo</Button>
      </div>
      <MappingModal value={mapping} busy={busy} onClose={() => { setMapping(null); setMaps({}); }} onConfirm={confirm} />
    </Card>
  );
}
