import { useCallback, useEffect, useState } from "react";
import CompanyPicker, { usePageCompany } from "../../components/CompanyPicker";
import { Button, Card, Empty, ErrorBox, Field, Loading, Notice, PageHeader, Tabs, useToast } from "../../components/ui";
import { api, errorMessage } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { fmtDateTime } from "../../lib/format";
import CheckResult from "./CheckResult";
import CheckRules from "./CheckRules";
import { MappingModal, TariffSelect, monthLabel, monthOptions } from "./shared";

const FILES = { master: "Rendicontazione", daily: "Daily" };
const validFor = (tariffs, kind, month) => tariffs.filter((t) => t.kind === kind && t.valid_from <= month && (!t.valid_to || t.valid_to >= month));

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
            {checks.map((c) => <option key={c.id} value={c.id}>{monthLabel(c.month)} · {fmtDateTime(c.at)} · {c.master_file}</option>)}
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
  const months = monthOptions();
  const [month, setMonth] = useState(months[0]);
  const [files, setFiles] = useState({ master: null, daily: null });
  const [chosen, setChosen] = useState({});
  const [review, setReview] = useState(false);
  const [maps, setMaps] = useState({});
  const [mapping, setMapping] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gara = chosen.gara ?? validFor(setup.tariffs, "committente", month)[0]?.id ?? "";
  const table = chosen.table ?? validFor(setup.tariffs, "strutture", month)[0]?.id ?? "";

  const run = async (currentMaps) => {
    const fd = new FormData();
    fd.append("month", month);
    fd.append("master", files.master);
    fd.append("daily", files.daily);
    fd.append("review", String(review));
    if (gara) fd.append("gara_id", gara);
    if (table) fd.append("table_id", table);
    Object.entries(currentMaps).forEach(([k, v]) => fd.append(`${k}_mapping`, JSON.stringify(v)));
    setBusy(true);
    setError("");
    try {
      const r = await api.post(`/companies/${company.id}/commission-checks`, fd);
      if (r.data.needs_mapping) {
        setMapping({ ...r.data, title: FILES[r.data.which],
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
    const next = { ...maps, [mapping.which]: m };
    setMaps(next);
    run(next);
  };

  return (
    <Card title="Nuovo controllo" subtitle="A ogni controllo carica la Rendicontazione aggiornata e il Daily. I file vengono abbinati per codice cliente / Customer no.">
      <div className="grid gap-4 lg:grid-cols-2">
        {Object.entries(FILES).map(([k, label]) => (
          <Field key={k} label={k === "master" ? "Rendicontazione (file master)" : "Daily (il nostro file)"} htmlFor={`file-${k}`}>
            <input id={`file-${k}`} data-testid={`check-${k}-file`} aria-label={label} type="file" accept=".xlsx,.xlsm,.xls,.csv" className="input py-2"
              onChange={(e) => { setFiles({ ...files, [k]: e.target.files?.[0] || null }); setMaps({}); }} />
          </Field>
        ))}
        <Field label="Mese" htmlFor="check-month">
          <select id="check-month" data-testid="check-month-select" className="input" value={month} onChange={(e) => { setMonth(e.target.value); setChosen({}); }}>
            {months.map((m) => <option key={m} value={m}>{monthLabel(m)}</option>)}
          </select>
        </Field>
        <Field label="Gare del committente" htmlFor="check-gara"><TariffSelect id="check-gara" tariffs={setup.tariffs} kind="committente" value={gara} onChange={(v) => setChosen({ ...chosen, gara: v })} /></Field>
        <Field label="Nostra tabella per le strutture" htmlFor="check-table"><TariffSelect id="check-table" tariffs={setup.tariffs} kind="strutture" value={table} onChange={(v) => setChosen({ ...chosen, table: v })} /></Field>
        <label className="flex items-center gap-2 self-end pb-3 text-sm">
          <input type="checkbox" data-testid="check-review-columns" className="h-4 w-4" checked={review} onChange={(e) => setReview(e.target.checked)} /> Fammi controllare le colonne prima
        </label>
      </div>
      <div className="mt-4 flex flex-col gap-3">
        {(!gara || !table) && (
          <Notice tone="orange">
            {!gara && "Senza gare del committente vedi chi è stato pagato, ma non le differenze di importo. "}
            {!table && "Senza la nostra tabella i file delle strutture escono senza compenso. "}
            <button type="button" data-testid="check-go-rules" className="font-semibold underline" onClick={goToRules}>Inseriscile qui</button>
          </Notice>
        )}
        <ErrorBox>{error}</ErrorBox>
        <Button data-testid="check-run-button" className="self-start" loading={busy} disabled={!files.master || !files.daily} onClick={() => run({})}>Avvia il controllo</Button>
      </div>
      <MappingModal value={mapping} busy={busy} onClose={() => { setMapping(null); setMaps({}); }} onConfirm={confirm} />
    </Card>
  );
}
