import { useRef, useState } from "react";
import { Badge, Button, Card, Empty, ErrorBox, Field, Modal, Notice, useToast } from "../../components/ui";
import { centsToInput } from "../../lib/accounting";
import { api, errorMessage } from "../../lib/api";
import { SERVICES, monthLabel, servicesLabel } from "./shared";
import { TariffGrid, TariffView } from "./TariffTable";

const KINDS = {
  base: { title: "Compensi base del committente", subtitle: "Quanto ci paga il committente per ogni offerta, senza soglie. La tabella vale dal mese indicato finché non ne inserisci una nuova", add: "Nuova tabella", empty: "Nessuna tabella: senza, il compenso base non viene controllato" },
  committente: { title: "Gare del committente", subtitle: "Compenso ad obiettivo. La soglia conta i contratti validi del Daily, nel mese in cui sono stati inseriti", add: "Inserisci a mano", empty: "Nessuna gara inserita" },
  strutture: { title: "Nostre gare per le strutture", subtitle: "Compenso delle strutture. La soglia conta i contratti della Produzione lorda, nel mese in cui sono stati inseriti", add: "Inserisci a mano", empty: "Nessuna gara inserita" },
};
const COUNT = { total: "Tutti i contratti della gara", service: "Separati per servizio", row: "Separati per offerta", shp: "Solo i contratti SHP della struttura" };
const countBy = (t) => (t.count_what === "shp" ? "shp" : t.count_by || (t.per_offer ? "row" : "total"));

/** Nuova tabella base: parte dall'ultima e aggiunge le offerte trovate nelle gare, da completare con l'importo. */
function newBase(tariffs) {
  const last = tariffs.find((t) => t.kind === "base");
  const rows = (last?.rows || []).map((r) => ({ ...r }));
  const seen = new Set(rows.map((r) => `${r.offer.toLowerCase()}|${r.service || ""}`));
  tariffs.filter((t) => t.kind === "committente").flatMap((t) => t.rows).forEach((r) => {
    const key = `${r.offer.toLowerCase()}|${r.service || ""}`;
    if (!r.offer || seen.has(key) || /liste hot/i.test(r.offer)) return;
    seen.add(key);
    rows.push({ offer: r.offer, service: r.service, base_cents: null, tiers: [] });
  });
  return { kind: "base", name: "Compensi base", rows };
}

export default function CheckRules({ company, setup, canEdit, onChanged }) {
  const toast = useToast();
  const [edit, setEdit] = useState(null);
  const [pdfs, setPdfs] = useState({});
  const remove = async (t) => {
    if (!window.confirm(`Eliminare «${t.name}»?`)) return;
    try {
      await api.delete(`/commission-tariffs/${t.id}`);
      onChanged();
    } catch (e) {
      toast(errorMessage(e), "orange");
    }
  };
  const confirm = async (t) => {
    try {
      await api.post(`/commission-tariffs/${t.id}/confirm`);
      toast(`«${t.name}» confermata`);
      onChanged();
    } catch (e) {
      toast(errorMessage(e), "orange");
    }
  };
  const drafts = setup.tariffs.filter((t) => t.status === "bozza");
  return (
    <>
      {canEdit && Object.keys(LETTERS).map((kind) => <Letters key={kind} kind={kind} company={company} onRead={(docs, file) => { setPdfs((p) => ({ ...p, ...Object.fromEntries(docs.map((d) => [d.id, file])) })); onChanged(); }} />)}
      {drafts.length > 0 && (
        <Card title={`Da confermare (${drafts.length})`} subtitle="Confronta soglie e importi con la lettera. Una gara entra nei controlli solo dopo la conferma.">
          <TariffList items={drafts} canEdit={canEdit} onEdit={setEdit} onRemove={remove} onConfirm={confirm} pdfs={pdfs} />
        </Card>
      )}
      {Object.entries(KINDS).map(([kind, k]) => (
        <Card key={kind} title={k.title} subtitle={k.subtitle} actions={canEdit && (
          <Button variant="secondary" data-testid={`tariff-new-${kind}`} onClick={() => setEdit(kind === "base" ? newBase(setup.tariffs) : { kind })}>{k.add}</Button>
        )}>
          <TariffList items={setup.tariffs.filter((t) => t.kind === kind && t.status !== "bozza")} empty={k.empty} canEdit={canEdit} onEdit={setEdit} onRemove={remove} />
        </Card>
      ))}
      <Groups key={JSON.stringify(setup.groups)} company={company} setup={setup} canEdit={canEdit} onChanged={onChanged} />
      {edit && <TariffModal value={edit} companyId={company.id} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); toast("Soglie salvate"); onChanged(); }} />}
    </>
  );
}

const LETTERS = {
  committente: ["Lettere di gara del committente", "Carica i PDF del mese, anche tutti insieme (per esempio B2C e B2B): il sistema legge offerte, soglie e importi"],
  strutture: ["La nostra gara per le strutture", "Carica il PDF che inviate alle strutture (GARA TLS)"],
};

function Letters({ kind, company, onRead }) {
  const input = useRef(null);
  const [items, setItems] = useState([]);
  const busy = items.some((i) => i.state === "read");
  const one = async (file, mark) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("kind", kind);
    try {
      let letter = (await api.post(`/companies/${company.id}/commission-tariffs/read-pdf`, fd)).data;
      for (let i = 0; letter.status === "lettura" && i < 100; i += 1) {
        await new Promise((r) => { setTimeout(r, 3000); });
        letter = (await api.get(`/commission-letters/${letter.id}`)).data;
      }
      if (letter.status !== "letta") throw new Error(letter.error || "La lettura si è interrotta: riprova.");
      mark({ state: "ok", text: letter.tariffs.map((d) => `${d.name}${d.valid_from ? ` · ${monthLabel(d.valid_from)}` : " · mese non trovato"}`).join(", ") });
      onRead(letter.tariffs, file);
    } catch (e) {
      mark({ state: "error", text: e.response || e.request ? errorMessage(e) : e.message });
    }
  };
  const read = (list) => {
    const files = Array.from(list || []);
    input.current.value = "";
    setItems(files.map((f) => ({ name: f.name, state: "read" })));
    files.forEach((f, n) => one(f, (patch) => setItems((all) => all.map((x, i) => (i === n ? { ...x, ...patch } : x)))));
  };
  return (
    <Card title={LETTERS[kind][0]} subtitle={LETTERS[kind][1]}
      actions={<><input ref={input} type="file" accept=".pdf" multiple className="hidden" data-testid={`gare-pdf-file-${kind}`} onChange={(e) => read(e.target.files)} />
        <Button data-testid={`gare-pdf-button-${kind}`} loading={busy} onClick={() => input.current.click()}>{busy ? "Leggo le lettere…" : "Carica PDF"}</Button></>}>
      {items.length > 0 && (
        <ul className="flex flex-col gap-2 text-sm" data-testid={`gare-pdf-progress-${kind}`}>
          {items.map((i, n) => (
            <li key={`${i.name}-${n}`} className="flex flex-wrap items-center gap-2">
              <Badge tone={{ ok: "blue", error: "orange" }[i.state] || "gray"}>{{ read: "Lettura in corso, circa un minuto", ok: "Letta", error: "Non letta" }[i.state]}</Badge>
              <b className="break-all">{i.name}</b> <span className="text-muted">{i.text}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function TariffList({ items, empty, canEdit, onEdit, onRemove, onConfirm, pdfs = {} }) {
  if (!items.length) return <Empty title={empty} />;
  return (
    <ul className="flex flex-col divide-y divide-soft">
      {items.map((t) => (
        <li key={t.id} className="flex flex-wrap items-start justify-between gap-3 py-3 text-sm" data-testid={`tariff-${t.id}`}>
          <div className="min-w-0 max-w-full">
            <b>{t.name}</b> <Badge className="ml-1">{t.kind === "base" ? "Compensi base" : t.kind === "strutture" ? "Per le strutture" : "Committente"}</Badge> <Badge className="ml-1">{servicesLabel(t.services)}</Badge>{countBy(t) !== "total" && <Badge className="ml-1">{COUNT[countBy(t)]}</Badge>}
            <span className="block text-muted">{!t.valid_from ? "Mese non trovato: indicalo" : t.valid_to === t.valid_from ? monthLabel(t.valid_from) : `Da ${monthLabel(t.valid_from)}${t.valid_to ? ` a ${monthLabel(t.valid_to)}` : " (senza scadenza)"}`}</span>
            <TariffView tariff={t} />
            {t.exclude?.length > 0 && <span className="mt-1 block text-xs text-muted">Offerte escluse: {t.exclude.join(", ")}</span>}
            {t.note && <span className="mt-1 block text-xs text-warn-text">Note: {t.note}</span>}
          </div>
          {canEdit && <div className="flex flex-wrap gap-1">
            {onConfirm && <Button className="min-h-[36px]" data-testid={`tariff-confirm-${t.id}`} onClick={() => onConfirm(t)}>Conferma</Button>}
            {pdfs[t.id] && <Button variant="ghost" className="min-h-[36px] px-2" onClick={() => window.open(URL.createObjectURL(pdfs[t.id]), "_blank")}>Apri il PDF</Button>}
            <Button variant="ghost" className="min-h-[36px] px-2" data-testid={`tariff-edit-${t.id}`} onClick={() => onEdit(t)}>{onConfirm ? "Controlla e modifica" : "Modifica"}</Button>
            <Button variant="ghost" className="min-h-[36px] px-2 text-warn-text" onClick={() => onRemove(t)}>Elimina</Button></div>}
        </li>
      ))}
    </ul>
  );
}

const money = (v) => (v === null || v === undefined ? "" : centsToInput(v));

function toForm(value) {
  const rows = value.rows?.length ? value.rows : [{ offer: "", tiers: [{ min: 1 }] }];
  const mins = [...new Set(rows.flatMap((r) => (r.tiers || []).map((t) => t.min)))].sort((a, b) => a - b);
  return {
    kind: value.kind, name: value.name || "", valid_from: value.valid_from || (value.id ? "" : new Date().toISOString().slice(0, 7)), valid_to: value.valid_to || "",
    services: value.services || [], count: countBy(value), exclude: (value.exclude || []).join(", "), note: value.note || "",
    withBase: value.kind === "base" || (value.kind === "committente" && rows.some((r) => r.base_cents)),
    grid: { mins: mins.map(String), rows: rows.map((r) => ({ offer: r.offer, service: r.service || "", mnp: r.mnp || "", base: money(r.base_cents), m6: r.m6_cents ? money(r.m6_cents) : "",
      amounts: mins.map((m) => money(r.tiers.find((t) => t.min === m)?.amount_cents)) })) },
  };
}

function toBody(f) {
  const { mins, rows } = f.grid;
  return {
    kind: f.kind, name: f.name, valid_from: f.valid_from, valid_to: f.valid_to || null, services: f.services, note: f.note,
    count_by: f.count === "shp" ? "total" : f.count, count_what: f.count === "shp" ? "shp" : "own", exclude: f.exclude.split(",").map((w) => w.trim()).filter(Boolean),
    rows: rows.filter((r) => f.kind !== "base" || r.base.trim()).map((r) => ({ offer: r.offer, service: r.service || null, mnp: r.mnp || null, base: r.base || "0", m6: r.m6 || "0",
      tiers: f.kind === "base" ? [] : mins.map((m, j) => ({ min: Number(m) || 0, amount: r.amounts[j] })).filter((t) => t.amount.trim()) })),
  };
}

function TariffModal({ value, companyId, onClose, onSaved }) {
  const [f, setF] = useState(() => toForm(value));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const isBase = f.kind === "base";
  const toggleService = (k) => {
    const services = Object.keys(SERVICES).filter((s) => (s === k ? !f.services.includes(s) : f.services.includes(s)));
    setF({ ...f, services, grid: { ...f.grid, rows: f.grid.rows.map((r) => (r.service && services.length && !services.includes(r.service) ? { ...r, service: "" } : r)) } });
  };
  const save = async () => {
    setBusy(true);
    try {
      if (value.id) await api.put(`/commission-tariffs/${value.id}`, toBody(f));
      else await api.post(`/companies/${companyId}/commission-tariffs`, toBody(f));
      onSaved();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };
  return (
    <Modal open wide onClose={onClose} title={KINDS[f.kind].title}
      footer={<><Button variant="secondary" onClick={onClose}>Annulla</Button><Button data-testid="tariff-save" loading={busy} onClick={save}>{value.status === "bozza" ? "Confermo, salva" : "Salva"}</Button></>}>
      <div className="flex flex-col gap-4">
        {value.status === "bozza" && <Notice tone="orange">Valori letti dal PDF con l'assistente: confrontali con il documento prima di salvare. Si usano solo dopo la tua conferma.</Notice>}
        {isBase && <Notice>Scrivi l'importo accanto a ogni offerta. Le righe senza importo non vengono salvate.</Notice>}
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Nome" htmlFor="ta-n"><input id="ta-n" data-testid="tariff-name" className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <Field label={isBase ? "Vale dal mese" : "Dal mese"} htmlFor="ta-f"><input id="ta-f" data-testid="tariff-from" type="month" className="input" value={f.valid_from} onChange={(e) => setF({ ...f, valid_from: e.target.value })} /></Field>
          <Field label="Al mese (facoltativo)" htmlFor="ta-t"><input id="ta-t" type="month" className="input" value={f.valid_to} onChange={(e) => setF({ ...f, valid_to: e.target.value })} /></Field>
        </div>
        {!isBase && (
          <div className="grid gap-3 sm:grid-cols-3">
            <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
              <legend className="label mb-2">Servizi (nessuno = tutti)</legend>
              {Object.entries(SERVICES).map(([k, v]) => <label key={k} className="flex items-center gap-2"><input type="checkbox" className="h-4 w-4" data-testid={`tariff-service-${k}`} checked={f.services.includes(k)} onChange={() => toggleService(k)} /> {v}</label>)}
            </fieldset>
            <Field label="Che cosa conta per la soglia" htmlFor="ta-count">
              <select id="ta-count" data-testid="tariff-count-by" className="input" value={f.count} onChange={(e) => setF({ ...f, count: e.target.value })}>
                {Object.entries(COUNT).filter(([k]) => k !== "shp" || f.kind === "strutture").map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </Field>
            <Field label="Offerte escluse (separate da virgola)" htmlFor="ta-ex"><input id="ta-ex" data-testid="tariff-exclude" className="input" placeholder="Placet" value={f.exclude} onChange={(e) => setF({ ...f, exclude: e.target.value })} /></Field>
          </div>
        )}
        <TariffGrid kind={f.kind} services={f.services.length ? f.services : Object.keys(SERVICES)} withBase={f.withBase} value={f.grid} onChange={(grid) => setF({ ...f, grid })} />
        <Field label="Note" htmlFor="ta-note" hint="Regole che il calcolo non applica, per esempio bonus, malus e gettoni extra"><textarea id="ta-note" className="input min-h-[70px] py-2" value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></Field>
        <ErrorBox>{error}</ErrorBox>
      </div>
    </Modal>
  );
}

function Groups({ company, setup, canEdit, onChanged }) {
  const toast = useToast();
  const [groups, setGroups] = useState(setup.groups.map((g) => ({ name: g.name, members: g.members.join("\n") })));
  const [error, setError] = useState("");
  const set = (i, patch) => setGroups(groups.map((g, n) => (n === i ? { ...g, ...patch } : g)));
  const save = async () => {
    try {
      await api.put(`/companies/${company.id}/commission-structure-groups`, { groups: groups.map((g) => ({ name: g.name, members: g.members.split("\n").filter((m) => m.trim()) })) });
      setError("");
      toast("Gruppi salvati");
      onChanged();
    } catch (e) {
      setError(errorMessage(e));
    }
  };
  const taken = groups.flatMap((g) => g.members.toLowerCase().split("\n").map((m) => m.trim()));
  const free = setup.known_structures.filter((n) => !taken.includes(n.toLowerCase()));
  return (
    <Card title="Strutture che collaborano" subtitle="Le strutture dello stesso gruppo sommano le attivazioni per raggiungere la soglia"
      actions={canEdit && <Button variant="secondary" data-testid="group-add" onClick={() => setGroups([...groups, { name: "", members: "" }])}>Nuovo gruppo</Button>}>
      <div className="flex flex-col gap-4">
        {groups.length === 0 && <p className="text-sm text-muted">Nessun gruppo: ogni struttura conta solo le sue attivazioni.</p>}
        {groups.map((g, i) => (
          <div key={i} className="grid gap-3 rounded-lg border border-line p-4 sm:grid-cols-[1fr_2fr_auto]">
            <Field label="Nome del gruppo" htmlFor={`gr-n-${i}`}><input id={`gr-n-${i}`} data-testid={`group-name-${i}`} className="input" disabled={!canEdit} value={g.name} onChange={(e) => set(i, { name: e.target.value })} /></Field>
            <Field label="Strutture, una per riga (come nel Daily)" htmlFor={`gr-m-${i}`}>
              <textarea id={`gr-m-${i}`} data-testid={`group-members-${i}`} className="input min-h-[96px] py-2" disabled={!canEdit} value={g.members} onChange={(e) => set(i, { members: e.target.value })} />
              {canEdit && free.length > 0 && <div className="flex flex-wrap gap-1.5">{free.map((n) => (
                <button key={n} type="button" className="rounded-full bg-accent-soft px-2.5 py-1 text-xs font-semibold text-accent-dark" onClick={() => set(i, { members: `${g.members.trim()}${g.members.trim() ? "\n" : ""}${n}` })}>+ {n}</button>
              ))}</div>}
            </Field>
            {canEdit && <Button variant="ghost" className="text-warn-text" onClick={() => setGroups(groups.filter((_, n) => n !== i))}>Togli</Button>}
          </div>
        ))}
        <ErrorBox>{error}</ErrorBox>
        {canEdit && (groups.length > 0 || setup.groups.length > 0) && <Button className="self-start" data-testid="groups-save" onClick={save}>Salva gruppi</Button>}
      </div>
    </Card>
  );
}
