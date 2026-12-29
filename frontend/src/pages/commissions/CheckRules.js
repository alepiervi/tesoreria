import { useRef, useState } from "react";
import { Badge, Button, Card, Empty, ErrorBox, Field, Modal, Notice, useToast } from "../../components/ui";
import { centsToInput } from "../../lib/accounting";
import { api, errorMessage } from "../../lib/api";
import { eur } from "../../lib/format";
import { SERVICES, monthLabel, servicesLabel } from "./shared";

const KINDS = {
  committente: { title: "Gare del committente", subtitle: "Quanto deve pagarci il committente: compenso base e compenso ad obiettivo per ogni attivazione", add: "Inserisci a mano", empty: "Nessuna gara inserita" },
  strutture: { title: "Nostre tabelle per le strutture", subtitle: "Una per ogni gara (Energia, Telefonia…). Raggiunta una soglia, l'importo vale per tutte le attivazioni pagate della struttura", add: "Nuova tabella", empty: "Nessuna tabella inserita" },
};
const COUNT = { total: "Tutte insieme", service: "Separate per servizio", row: "Separate per ogni riga" };
const countBy = (t) => t.count_by || (t.per_offer ? "row" : "total");
const emptyRow = () => ({ offer: "", service: "", base: "", tiers: [{ min: "1", amount: "" }] });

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
      {canEdit && <Letters company={company} onRead={(docs, file) => { setPdfs((p) => ({ ...p, ...Object.fromEntries(docs.map((d) => [d.id, file])) })); onChanged(); }} />}
      {drafts.length > 0 && (
        <Card title={`Da confermare (${drafts.length})`} subtitle="Confronta soglie e importi con la lettera. Una gara entra nei controlli solo dopo la conferma.">
          <TariffList items={drafts} canEdit={canEdit} onEdit={setEdit} onRemove={remove} onConfirm={confirm} pdfs={pdfs} />
        </Card>
      )}
      {Object.entries(KINDS).map(([kind, k]) => (
        <Card key={kind} title={k.title} subtitle={k.subtitle} actions={canEdit && (
          <Button variant="secondary" data-testid={`tariff-new-${kind}`} onClick={() => setEdit({ kind })}>{k.add}</Button>
        )}>
          <TariffList items={setup.tariffs.filter((t) => t.kind === kind && t.status !== "bozza")} empty={k.empty} canEdit={canEdit} onEdit={setEdit} onRemove={remove} />
        </Card>
      ))}
      <Groups key={JSON.stringify(setup.groups)} company={company} setup={setup} canEdit={canEdit} onChanged={onChanged} />
      {edit && <TariffModal value={edit} companyId={company.id} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); toast("Soglie salvate"); onChanged(); }} />}
    </>
  );
}

function Letters({ company, onRead }) {
  const input = useRef(null);
  const [items, setItems] = useState([]);
  const busy = items.some((i) => i.state === "wait" || i.state === "read");
  const read = async (list) => {
    const files = Array.from(list || []);
    input.current.value = "";
    if (!files.length) return;
    setItems(files.map((f) => ({ name: f.name, state: "wait" })));
    const mark = (n, patch) => setItems((all) => all.map((x, i) => (i === n ? { ...x, ...patch } : x)));
    for (let n = 0; n < files.length; n += 1) {
      mark(n, { state: "read" });
      const fd = new FormData();
      fd.append("file", files[n]);
      try {
        const r = await api.post(`/companies/${company.id}/commission-tariffs/read-pdf`, fd);
        mark(n, { state: "ok", text: r.data.map((d) => `${d.name}${d.valid_from ? ` · ${monthLabel(d.valid_from)}` : " · mese non trovato"}`).join(", ") });
        onRead(r.data, files[n]);
      } catch (e) {
        mark(n, { state: "error", text: errorMessage(e) });
      }
    }
  };
  return (
    <Card title="Lettere di gara" subtitle="Carica i PDF del mese, anche tutti insieme: il sistema riconosce gara, mese, servizi, soglie e importi"
      actions={<><input ref={input} type="file" accept=".pdf" multiple className="hidden" data-testid="gare-pdf-file" onChange={(e) => read(e.target.files)} />
        <Button data-testid="gare-pdf-button" loading={busy} onClick={() => input.current.click()}>{busy ? "Leggo le lettere…" : "Carica le lettere (PDF)"}</Button></>}>
      {items.length > 0 && (
        <ul className="flex flex-col gap-2 text-sm" data-testid="gare-pdf-progress">
          {items.map((i, n) => (
            <li key={`${i.name}-${n}`} className="flex flex-wrap items-center gap-2">
              <Badge tone={{ ok: "blue", error: "orange" }[i.state] || "gray"}>{{ wait: "In attesa", read: "Lettura in corso", ok: "Letta", error: "Non letta" }[i.state]}</Badge>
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
          <div className="min-w-0">
            <b>{t.name}</b> <Badge className="ml-1">{servicesLabel(t.services)}</Badge>{countBy(t) !== "total" && <Badge className="ml-1">{COUNT[countBy(t)]}</Badge>}
            <span className="block text-muted">{!t.valid_from ? "Mese non trovato: indicalo" : t.valid_to === t.valid_from ? monthLabel(t.valid_from) : `Da ${monthLabel(t.valid_from)}${t.valid_to ? ` a ${monthLabel(t.valid_to)}` : " (senza scadenza)"}`}</span>
            {t.rows.map((r, i) => (
              <span key={i} className="block">{[SERVICES[r.service], r.offer].filter(Boolean).join(" · ") || "Tutte le offerte"}: {[t.kind === "committente" && `base ${eur(r.base_cents)}`, ...r.tiers.map((x) => `da ${x.min}: ${eur(x.amount_cents)}`)].filter(Boolean).join(" · ")}</span>
            ))}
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

function TariffModal({ value, companyId, onClose, onSaved }) {
  const [f, setF] = useState(() => ({
    kind: value.kind, name: value.name || "", valid_from: value.valid_from || (value.id ? "" : new Date().toISOString().slice(0, 7)), valid_to: value.valid_to || "",
    services: value.services || [], count_by: countBy(value), note: value.note || "",
    rows: value.rows?.length ? value.rows.map((r) => ({ offer: r.offer, service: r.service || "", base: centsToInput(r.base_cents), tiers: r.tiers.map((t) => ({ min: String(t.min), amount: centsToInput(t.amount_cents) })) })) : [emptyRow()],
  }));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const setRow = (i, patch) => setF({ ...f, rows: f.rows.map((r, n) => (n === i ? { ...r, ...patch } : r)) });
  const toggleService = (k) => {
    const services = Object.keys(SERVICES).filter((s) => (s === k ? !f.services.includes(s) : f.services.includes(s)));
    setF({ ...f, services, rows: f.rows.map((r) => (r.service && services.length && !services.includes(r.service) ? { ...r, service: "" } : r)) });
  };
  const save = async () => {
    setBusy(true);
    try {
      const body = { ...f, valid_to: f.valid_to || null,
        rows: f.rows.map((r) => ({ offer: r.offer, service: r.service || null, base: r.base || "0", tiers: r.tiers.map((t) => ({ min: Number(t.min) || 0, amount: t.amount || "0" })) })) };
      if (value.id) await api.put(`/commission-tariffs/${value.id}`, body);
      else await api.post(`/companies/${companyId}/commission-tariffs`, body);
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
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Nome" htmlFor="ta-n"><input id="ta-n" data-testid="tariff-name" className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <Field label="Dal mese" htmlFor="ta-f"><input id="ta-f" data-testid="tariff-from" type="month" className="input" value={f.valid_from} onChange={(e) => setF({ ...f, valid_from: e.target.value })} /></Field>
          <Field label="Al mese (facoltativo)" htmlFor="ta-t"><input id="ta-t" type="month" className="input" value={f.valid_to} onChange={(e) => setF({ ...f, valid_to: e.target.value })} /></Field>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
            <legend className="label mb-2">Servizi (nessuno = tutti)</legend>
            {Object.entries(SERVICES).map(([k, v]) => <label key={k} className="flex items-center gap-2"><input type="checkbox" className="h-4 w-4" data-testid={`tariff-service-${k}`} checked={f.services.includes(k)} onChange={() => toggleService(k)} /> {v}</label>)}
          </fieldset>
          <Field label="Attivazioni che contano per la soglia" htmlFor="ta-count">
            <select id="ta-count" data-testid="tariff-count-by" className="input" value={f.count_by} onChange={(e) => setF({ ...f, count_by: e.target.value })}>
              {Object.entries(COUNT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </Field>
        </div>
        {f.rows.map((r, i) => (
          <TariffRow key={i} index={i} row={r} services={f.services.length ? f.services : Object.keys(SERVICES)} withBase={f.kind === "committente"} onChange={(p) => setRow(i, p)}
            onRemove={f.rows.length > 1 ? () => setF({ ...f, rows: f.rows.filter((_, n) => n !== i) }) : null} />
        ))}
        <Button variant="secondary" className="self-start" data-testid="tariff-add-row" onClick={() => setF({ ...f, rows: [...f.rows, emptyRow()] })}>Aggiungi offerta</Button>
        <Field label="Note" htmlFor="ta-note" hint="Regole che il calcolo non applica, per esempio premi fissi o penali"><textarea id="ta-note" className="input min-h-[70px] py-2" value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></Field>
        <ErrorBox>{error}</ErrorBox>
      </div>
    </Modal>
  );
}

function TariffRow({ index, row, services, withBase, onChange, onRemove }) {
  const setTier = (i, k, v) => onChange({ tiers: row.tiers.map((t, n) => (n === i ? { ...t, [k]: v } : t)) });
  const id = (s) => `tr-${index}-${s}`;
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-line p-4">
      <div className="grid items-end gap-3 sm:grid-cols-[2fr_1fr_1fr_auto]">
        <Field label="Offerta (vuoto = tutte)" htmlFor={id("o")}><input id={id("o")} data-testid={`tariff-offer-${index}`} className="input" value={row.offer} onChange={(e) => onChange({ offer: e.target.value })} /></Field>
        <Field label="Servizio" htmlFor={id("s")}>
          <select id={id("s")} data-testid={`tariff-row-service-${index}`} className="input" value={row.service} onChange={(e) => onChange({ service: e.target.value })}>
            <option value="">Tutti</option>
            {services.map((k) => <option key={k} value={k}>{SERVICES[k]}</option>)}
          </select>
        </Field>
        {withBase ? <Field label="Compenso base €" htmlFor={id("b")}><input id={id("b")} data-testid={`tariff-base-${index}`} inputMode="decimal" className="input" value={row.base} onChange={(e) => onChange({ base: e.target.value })} /></Field> : <span />}
        {onRemove && <Button variant="ghost" className="text-warn-text" onClick={onRemove}>Togli</Button>}
      </div>
      {row.tiers.map((t, i) => (
        <div key={i} className="grid grid-cols-[1fr_1fr_auto] items-end gap-3">
          <Field label="Da attivazioni" htmlFor={id(`m${i}`)}><input id={id(`m${i}`)} data-testid={`tariff-min-${index}-${i}`} inputMode="numeric" className="input" value={t.min} onChange={(e) => setTier(i, "min", e.target.value)} /></Field>
          <Field label="€ per ogni attivazione" htmlFor={id(`a${i}`)}><input id={id(`a${i}`)} data-testid={`tariff-amount-${index}-${i}`} inputMode="decimal" className="input" value={t.amount} onChange={(e) => setTier(i, "amount", e.target.value)} /></Field>
          <Button variant="ghost" className="text-warn-text" aria-label="Togli soglia" onClick={() => onChange({ tiers: row.tiers.filter((_, n) => n !== i) })}>✕</Button>
        </div>
      ))}
      <Button variant="ghost" className="self-start" data-testid={`tariff-add-tier-${index}`} onClick={() => onChange({ tiers: [...row.tiers, { min: "", amount: "" }] })}>Aggiungi soglia</Button>
    </div>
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
