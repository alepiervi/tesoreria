"""Controllo incrociato tra Rendicontazione e Daily, tabelle delle soglie e gruppi di strutture."""
import asyncio
import hashlib
import logging
import re
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool

from .. import audit
from ..db import get_db
from ..deps import get_current_user
from ..integrations import storage
from ..integrations.ai import get_ai
from ..services import commission_check as cc
from ..services.commissions import CommissionError, norm
from ..utils import new_id, now_iso, to_cents
from .commissions import _company, _month, _read
from .common import load

router = APIRouter(tags=["commission-checks"])
log = logging.getLogger(__name__)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def _load(collection: str, obj_id: str, user: dict, permission: str) -> dict:
    doc, _ = await load(collection, obj_id, user, permission)
    if doc.get("deleted_at"):
        raise HTTPException(404, "Elemento non trovato.")
    return doc


async def _hide(collection: str, obj_id: str, user: dict) -> None:
    """Eliminazione reversibile: il documento resta nel database ma non si vede più."""
    await get_db()[collection].update_one({"id": obj_id}, {"$set": {"deleted_at": now_iso(), "deleted_by": user["id"]}})


# ---------------- soglie e gruppi

class TierIn(BaseModel):
    min: int
    amount: str = "0"


class TariffRowIn(BaseModel):
    offer: str = ""
    service: str | None = None
    mnp: str | None = None
    base: str = "0"
    m6: str = "0"
    tiers: list[TierIn] = []


class TariffIn(BaseModel):
    kind: str
    name: str
    valid_from: str
    valid_to: str | None = None
    services: list[str] = []
    count_by: str = "total"
    count_what: str = "own"
    exclude: list[str] = []
    rows: list[TariffRowIn]
    note: str = ""


def _tariff_doc(body: TariffIn) -> dict:
    if body.kind not in {"committente", "strutture", "base"}:
        raise HTTPException(400, "Tipo di tabella non valido.")
    if not body.name.strip():
        raise HTTPException(400, "Indica un nome.")
    _month(body.valid_from)
    if body.count_by not in {"total", "service", "row"} or body.count_what not in {"own", "shp"} or not set(body.services) <= set(cc.SERVICES):
        raise HTTPException(400, "Servizi o conteggio delle soglie non validi.")
    if body.valid_to and _month(body.valid_to) < body.valid_from:
        raise HTTPException(400, "Il mese finale viene prima di quello iniziale.")
    rows, seen = [], set()
    for r in body.rows:
        service = r.service or None
        if service and service not in (body.services or cc.SERVICES):
            raise HTTPException(400, "Una riga riguarda un servizio non compreso nella gara.")
        if (norm(r.offer), service, r.mnp or None) in seen:
            raise HTTPException(400, f"L'offerta «{r.offer or 'tutte'}» è ripetuta.")
        seen.add((norm(r.offer), service, r.mnp or None))
        try:
            base = to_cents(r.base or "0") if body.kind != "strutture" else 0
            m6 = to_cents(r.m6 or "0")
            tiers = [] if body.kind == "base" else [{"min": t.min, "amount_cents": to_cents(t.amount or "0")} for t in r.tiers]
        except ValueError:
            raise HTTPException(400, "Ci sono importi non validi.")
        if base < 0 or m6 < 0 or any(t["min"] < 0 or t["amount_cents"] < 0 for t in tiers):
            raise HTTPException(400, "Le soglie e gli importi non possono essere negativi.")
        if len({t["min"] for t in tiers}) != len(tiers):
            raise HTTPException(400, "La stessa soglia è ripetuta.")
        if body.kind == "strutture" and not tiers:
            raise HTTPException(400, "Ogni riga deve avere almeno una soglia.")
        rows.append({"offer": r.offer.strip(), "service": service, "mnp": r.mnp if r.mnp in {"si", "no"} else None, "base_cents": base, "m6_cents": m6,
                      "tiers": sorted(tiers, key=lambda t: t["min"])})
    if not rows:
        raise HTTPException(400, "Aggiungi almeno una riga.")
    return {"kind": body.kind, "name": body.name.strip(), "valid_from": body.valid_from, "valid_to": body.valid_to or None,
            "services": [s for s in cc.SERVICES if s in body.services], "count_by": body.count_by, "count_what": body.count_what,
            "exclude": [w.strip() for w in body.exclude if w.strip()],
            "rows": rows, "note": body.note.strip(), "status": "confermata"}


@router.get("/companies/{company_id}/commission-check-setup")
async def setup(company_id: str, user: dict = Depends(get_current_user)):
    await _company(company_id, user, "view_commissions")
    db = get_db()
    settings = await db.commission_settings.find_one({"company_id": company_id}, {"_id": 0}) or {}
    names = {}
    async for c in db.commission_checks.find({"company_id": company_id, "deleted_at": None}, {"structures": 1}).sort("at", -1).limit(12):
        for s in c["structures"]:
            names.setdefault(s["key"], s["name"])
    return {"tariffs": await db.commission_tariffs.find({"company_id": company_id, "deleted_at": None}, {"_id": 0}).sort("valid_from", -1).to_list(500),
            "groups": settings.get("structure_groups") or [], "known_structures": sorted(names.values(), key=str.lower)}


_reading: set[asyncio.Task] = set()


async def _read_letter(letter: dict, data: bytes, user: dict) -> None:
    db = get_db()
    try:
        ai = get_ai()
        result = await ai.read_document(data, "application/pdf", cc.GARE_PROMPT + letter["name"]) if ai else None
        drafts = cc.drafts_from_ai(result) if isinstance(result, dict) else []
        if not drafts:
            raise RuntimeError("Non ho trovato tabelle con importi nel PDF.")
        docs = [{"id": new_id(), "company_id": letter["company_id"], "kind": letter["kind"], **d, "status": "bozza", "pdf_name": letter["name"],
                 "pdf_sha": letter["sha"], "created_at": now_iso()} for d in drafts]
        await db.commission_tariffs.insert_many([dict(d) for d in docs])
        await audit.log(user, "soglie_provvigioni", letter["company_id"], f"Lettera di gara letta: {letter['name']}")
        done = {"status": "letta", "tariffs": [{"id": d["id"], "name": d["name"], "valid_from": d["valid_from"]} for d in docs]}
    except RuntimeError as e:
        done = {"status": "errore", "error": f"{e} Riprova o inserisci la gara a mano."}
    except Exception:
        log.exception("Lettera di gara non letta")
        done = {"status": "errore", "error": "La lettura non è riuscita. Riprova o inserisci la gara a mano."}
    await db.commission_letters.update_one({"id": letter["id"]}, {"$set": done})


@router.post("/companies/{company_id}/commission-tariffs/read-pdf")
async def read_gare_pdf(company_id: str, file: UploadFile = File(...), kind: str = Form("committente"), user: dict = Depends(get_current_user)):
    """Avvia la lettura di una lettera di gara: può durare un minuto, quindi prosegue in background. Le tabelle lette restano «da confermare»."""
    await _company(company_id, user, "manage_commissions")
    if kind not in {"committente", "strutture"}:
        raise HTTPException(400, "Tipo di tabella non valido.")
    data = await _read(file)
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "Il file non è un PDF.")
    db = get_db()
    digest = hashlib.sha256(data).hexdigest()
    if await db.commission_tariffs.find_one({"company_id": company_id, "pdf_sha": digest, "deleted_at": None}, {"_id": 1}):
        raise HTTPException(400, "Questa lettera è già stata caricata.")
    letter = {"id": new_id(), "company_id": company_id, "kind": kind, "name": file.filename or "lettera.pdf", "sha": digest, "status": "lettura", "at": now_iso()}
    await db.commission_letters.insert_one(dict(letter))
    task = asyncio.create_task(_read_letter(letter, data, user))
    _reading.add(task)
    task.add_done_callback(_reading.discard)
    return letter


@router.get("/commission-letters/{letter_id}")
async def get_letter(letter_id: str, user: dict = Depends(get_current_user)):
    return await _load("commission_letters", letter_id, user, "view_commissions")


@router.post("/commission-tariffs/{tariff_id}/confirm")
async def confirm_tariff(tariff_id: str, user: dict = Depends(get_current_user)):
    t = await _load("commission_tariffs", tariff_id, user, "manage_commissions")
    if not t["valid_from"]:
        raise HTTPException(400, "Nella lettera non ho trovato il mese: apri «Controlla e modifica» e indicalo.")
    keys = [(norm(r["offer"]), r["service"], r.get("mnp")) for r in t["rows"]]
    if len(set(keys)) != len(keys):
        raise HTTPException(400, "Alcune offerte sono ripetute: apri «Controlla e modifica» e correggile.")
    await get_db().commission_tariffs.update_one({"id": tariff_id}, {"$set": {"status": "confermata"}})
    await audit.log(user, "soglie_provvigioni", t["company_id"], f"Confermata: {t['name']}")
    return {"ok": True}


@router.post("/companies/{company_id}/commission-tariffs")
async def add_tariff(company_id: str, body: TariffIn, user: dict = Depends(get_current_user)):
    await _company(company_id, user, "manage_commissions")
    doc = {"id": new_id(), "company_id": company_id, **_tariff_doc(body), "created_at": now_iso()}
    await get_db().commission_tariffs.insert_one(dict(doc))
    await audit.log(user, "soglie_provvigioni", company_id, doc["name"])
    return doc


@router.put("/commission-tariffs/{tariff_id}")
async def update_tariff(tariff_id: str, body: TariffIn, user: dict = Depends(get_current_user)):
    t = await _load("commission_tariffs", tariff_id, user, "manage_commissions")
    await get_db().commission_tariffs.update_one({"id": tariff_id}, {"$set": _tariff_doc(body)})
    await audit.log(user, "soglie_provvigioni", t["company_id"], body.name)
    return {"ok": True}


@router.delete("/commission-tariffs/{tariff_id}")
async def delete_tariff(tariff_id: str, user: dict = Depends(get_current_user)):
    t = await _load("commission_tariffs", tariff_id, user, "manage_commissions")
    await _hide("commission_tariffs", tariff_id, user)
    await audit.log(user, "soglie_provvigioni", t["company_id"], f"Eliminata: {t['name']}")
    return {"ok": True}


class GroupIn(BaseModel):
    name: str
    members: list[str]


class GroupsIn(BaseModel):
    groups: list[GroupIn]


@router.put("/companies/{company_id}/commission-structure-groups")
async def save_groups(company_id: str, body: GroupsIn, user: dict = Depends(get_current_user)):
    await _company(company_id, user, "manage_commissions")
    groups, names, seen = [], set(), set()
    for g in body.groups:
        members = list({norm(m): m.strip() for m in g.members if norm(m)}.values())
        if not norm(g.name) or len(members) < 2:
            raise HTTPException(400, "Ogni gruppo deve avere un nome e almeno due strutture.")
        if norm(g.name) in names:
            raise HTTPException(400, f"Il gruppo «{g.name}» è ripetuto.")
        names.add(norm(g.name))
        for m in members:
            if norm(m) in seen:
                raise HTTPException(400, f"{m} è in più di un gruppo.")
            seen.add(norm(m))
        groups.append({"name": g.name.strip(), "members": members})
    await get_db().commission_settings.update_one({"company_id": company_id}, {"$set": {"company_id": company_id, "structure_groups": groups}},
                                                  upsert=True)
    await audit.log(user, "gruppi_strutture", company_id, ", ".join(g["name"] for g in groups))
    return {"ok": True}


# ---------------- controlli

class MonthTariffs(BaseModel):
    gare: list[str] = []
    tables: list[str] = []


class CheckOptions(BaseModel):
    """production_months: mese di inserimento di ogni Produzione lorda, null se è nel file.
    master_months: mese di ogni Rendicontazione, null se va letto dal file. mappings: {"master-0": {servizio o "": {campo: colonna}}}."""
    master_months: list[str | None] = []
    production_months: list[str | None] = []
    tariffs: dict[str, MonthTariffs] = {}
    mappings: dict[str, dict[str, dict[str, str | None]]] = {}
    review: bool = False


async def _load_check(check_id: str, user: dict, permission: str) -> dict:
    c = await _load("commission_checks", check_id, user, permission)
    if "months" not in c:  # controlli salvati quando il mese era uno solo
        c = {**c, "months": [c["month"]], "tariffs": {c["month"]: {"gara": c["gara"], "table": c["table"]}},
             "has_gara": bool(c["gara"]), "has_table": bool(c["table"])}
    c["tariffs"] = {m: t if "gare" in t else {"gare": [t["gara"]] if t["gara"] else [], "tables": [t["table"]] if t["table"] else []}
                    for m, t in c["tariffs"].items()}
    for s in c["structures"]:
        s.setdefault("parts", s.get("months") or [{"month": c["months"][0], "paid": s["paid"], "production": s["production"],
                                                     "payout_cents": s["payout_cents"]}])
        for p in s["parts"]:
            p.setdefault("label", "")
    return c


async def _tariff(company_id: str, tariff_id: str, kind: str) -> dict:
    t = await get_db().commission_tariffs.find_one({"id": tariff_id, "company_id": company_id, "kind": kind, "deleted_at": None}, {"_id": 0})
    if not t:
        raise HTTPException(400, "La tabella scelta non esiste più.")
    if t.get("status") == "bozza":
        raise HTTPException(400, f"La gara «{t['name']}» è ancora da confermare.")
    return t


async def _calculate(company_id: str, raw: list[dict], months: list[str], chosen: dict[str, "MonthTariffs"],
                     production: list[dict] | None) -> tuple[dict, dict]:
    db = get_db()
    everything = await db.commission_tariffs.find({"company_id": company_id, "deleted_at": None, "status": {"$ne": "bozza"}}, {"_id": 0}) \
        .sort([("valid_from", -1), ("created_at", -1)]).to_list(None)

    def valid(kind: str, m: str) -> list[dict]:
        names = {}
        for t in everything:
            if t["kind"] == kind and t["valid_from"] <= m and (not t.get("valid_to") or t["valid_to"] >= m):
                names.setdefault(norm(t["name"]), t)
        return list(names.values())

    tariffs = {}
    for m in months:
        ids = chosen.get(m) or MonthTariffs()
        tariffs[m] = {"gare": [await _tariff(company_id, i, "committente") for i in dict.fromkeys(ids.gare)],
                      "tables": [await _tariff(company_id, i, "strutture") for i in dict.fromkeys(ids.tables)]}
    # contratti inseriti prima del periodo di pagamento: valgono le gare del loro mese
    for m in {cc.sale_month(x) for x in raw} - {None, *months}:
        tariffs[m] = {"gare": valid("committente", m), "tables": valid("strutture", m)}
    for m, t in tariffs.items():
        t["base"] = next(iter(valid("base", m)), None)
    settings = await db.commission_settings.find_one({"company_id": company_id}) or {}
    groups = settings.get("structure_groups") or []
    result = await run_in_threadpool(cc.compute, raw, months, tariffs, groups, production)
    return result, {"months": months, "tariffs": tariffs, "has_gara": any(t["gare"] for t in tariffs.values()) or result["has_base"],
                    "has_table": any(t["tables"] for t in tariffs.values()), "groups": groups, "structures": result["structures"],
                    "summary": result["summary"]}


async def _save_rows(check_id: str, company_id: str, rows: list[dict]) -> str:
    """Le righe hanno una versione: chi legge non vede mai un ricalcolo a metà."""
    version = new_id()
    docs = [{**r, "check_id": check_id, "company_id": company_id, "version": version, "n": i} for i, r in enumerate(rows)]
    db = get_db()
    for i in range(0, len(docs), 1000):
        await db.commission_check_rows.insert_many(docs[i:i + 1000])
    return version


def _period(first: str, last: str) -> list[str]:
    _month(first)
    if _month(last) < first:
        raise HTTPException(400, "Il mese finale viene prima di quello iniziale.")
    a, b = (int(m[:4]) * 12 + int(m[5:]) - 1 for m in (first, last))
    if b - a >= 12:
        raise HTTPException(400, "Puoi controllare al massimo 12 mesi alla volta.")
    return [f"{n // 12}-{n % 12 + 1:02d}" for n in range(a, b + 1)]


async def _read_all(files: list[UploadFile], label: str) -> list[tuple[str, bytes]]:
    if len(files) > 12:
        raise HTTPException(400, f"{label}: massimo 12 file alla volta.")
    out, seen = [], {}
    for f in files:
        data, name = await _read(f), f.filename or label
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            raise HTTPException(400, f"{label}: «{name}» e «{seen[digest]}» sono lo stesso file. Togline uno, altrimenti i dati si contano due volte.")
        seen[digest] = name
        out.append((name, data))
    return out


async def _store_masters(company_id: str, files: list[tuple[str, bytes]], places: list[list[dict]]) -> list[dict]:
    """Conserva le Rendicontazioni originali. Se l'archivio non risponde il controllo resta valido, senza il file unico."""
    out = []
    try:
        for (name, data), sheets in zip(files, places):
            path = f"{storage.APP_NAME}/rendicontazioni/{company_id}/{uuid.uuid4()}.bin"
            out.append({"name": name, "sheets": sheets, "path": await run_in_threadpool(storage.put_object, path, data, "application/octet-stream")})
    except Exception:
        log.exception("Rendicontazione non archiviata")
        return []
    return out


@router.post("/companies/{company_id}/commission-checks")
async def create_check(company_id: str, month_from: str = Form(...), month_to: str = Form(...), master: list[UploadFile] = File(...),
                       daily: list[UploadFile] = File(...), production: list[UploadFile] = File([]), options: str = Form("{}"), user: dict = Depends(get_current_user)):
    await _company(company_id, user, "manage_commissions")
    months = _period(month_from, month_to)
    try:
        opt = CheckOptions.model_validate_json(options)
    except ValidationError:
        raise HTTPException(400, "Opzioni del controllo non valide.")
    files = {"master": await _read_all(master, "Rendicontazione"), "daily": await _read_all(daily, "Daily"),
             "production": await _read_all(production, "Produzione lorda")}
    if len(opt.production_months) != len(production):
        opt.production_months = [None] * len(production)
    for m in filter(None, opt.production_months):
        _month(m)
    if len(opt.master_months) != len(master) or any(m and m not in months for m in opt.master_months):
        raise HTTPException(400, "Indica per ogni Rendicontazione un mese compreso nel periodo.")
    db = get_db()
    settings = await db.commission_settings.find_one({"company_id": company_id}) or {}
    parsed, used, ignored, places = {"master": [], "daily": [], "production": []}, {}, [], []
    try:
        for kind in ("master", "daily", "production"):
            old = settings.get(f"check_{kind}_mapping")
            used[kind] = settings.get(f"check_{kind}_mappings") or ({"": old} if old else {})
            for i, (name, data) in enumerate(files[kind]):
                r = await run_in_threadpool(cc.read_file, kind, name, data, opt.mappings.get(f"{kind}-{i}"), used[kind], opt.review,
                                            kind == "master" and not opt.master_months[i])
                if r.get("needs_mapping"):
                    return {**r, "key": f"{kind}-{i}", "filename": name}
                for t in r["tables"]:
                    if kind == "master":
                        for rec in t["records"]:
                            rec["_ref"] = cc.master_ref(i, t["place"]["title"], rec["_row"])
                    parsed[kind].append((t["records"], opt.master_months[i] if kind == "master" else opt.production_months[i] if kind == "production" else i, t["service"]))
                    used[kind] = {**used[kind], t["service"] or "": t["mapping"]}
                ignored += [f"{name}: {s}" for s in r["ignored"]]
                if kind == "master":
                    places.append([t["place"] for t in r["tables"]])
    except CommissionError as e:
        raise HTTPException(400, str(e))
    lorda = None
    if production:
        lorda, no_month = await run_in_threadpool(cc.read_production, parsed["production"], months)
        if no_month:
            raise HTTPException(400, f"Nella Produzione lorda {no_month} righe non hanno un mese di inserimento leggibile: scegli il mese accanto al file.")
        if not lorda:
            raise HTTPException(400, "Nella Produzione lorda non ho trovato strutture: controlla le colonne scelte.")
    raw, stats = await run_in_threadpool(cc.merge, parsed["master"], parsed["daily"], months)
    stats["ignored_sheets"] = ignored
    for key, what in (("unreadable", "importi non leggibili"), ("unreadable_months", "righe senza un mese di pagamento leggibile")):
        if stats[key]:
            raise HTTPException(400, f"Nella Rendicontazione ci sono {len(stats[key])} {what} (clienti {', '.join(stats[key][:5])}): "
                                     "controlla il file o le colonne scelte.")
    if stats["outside"] and not any(r["payments"] for r in raw):
        raise HTTPException(400, "Nella Rendicontazione non ci sono pagamenti nei mesi scelti.")
    if not any(r["payments"] for r in raw) or not any(r["daily_count"] for r in raw):
        raise HTTPException(400, "In uno dei file non ci sono codici cliente validi: controlla le colonne scelte.")
    result, computed = await _calculate(company_id, raw, months, opt.tariffs, lorda)
    await db.commission_settings.update_one({"company_id": company_id}, {"$set": {
        "company_id": company_id, "check_master_mappings": used["master"], "check_daily_mappings": used["daily"], "check_production_mappings": used["production"]}}, upsert=True)
    doc = {"id": new_id(), "company_id": company_id, "month": months[-1], "master_file": ", ".join(n for n, _ in files["master"]),
           "daily_file": ", ".join(n for n, _ in files["daily"]), "stats": stats, **computed,
           "production_file": ", ".join(n for n, _ in files["production"]), "production_rows": lorda, "at": now_iso(),
           "by_name": user.get("name") or user["email"]}
    doc["master_files"] = await _store_masters(company_id, files["master"], places)
    doc["version"] = await _save_rows(doc["id"], company_id, result["rows"])
    await db.commission_checks.insert_one(dict(doc))
    await audit.log(user, "controllo_provvigioni", company_id, cc.period_key(doc),
                    {"pagate": doc["summary"]["paid"], "differenze": doc["summary"]["different"]})
    return doc


@router.get("/companies/{company_id}/commission-checks")
async def list_checks(company_id: str, user: dict = Depends(get_current_user)):
    await _company(company_id, user, "view_commissions")
    return await get_db().commission_checks.find({"company_id": company_id, "deleted_at": None}, {
        "_id": 0, "id": 1, "month": 1, "months": 1, "at": 1, "by_name": 1, "master_file": 1, "daily_file": 1}).sort("at", -1).to_list(200)


@router.get("/commission-checks/{check_id}")
async def get_check(check_id: str, user: dict = Depends(get_current_user)):
    return await _load_check(check_id, user, "view_commissions")


FILTERS = {"pagate": {"status": "pagata"}, "differenze": {"different": True}, "non_pagate": {"status": "non_pagata"},
           "solo_master": {"status": "solo_master"}, "m6": {"status": "m6"}, "verificare": {"issues": {"$ne": []}}, "tutte": {}}


@router.get("/commission-checks/{check_id}/rows")
async def check_rows(check_id: str, view: str = "tutte", structure: str | None = None, month: str | None = None,
                     service: str | None = None, q: str | None = None, limit: int = Query(100, ge=1, le=2000), user: dict = Depends(get_current_user)):
    c = await _load_check(check_id, user, "view_commissions")
    query = {"check_id": check_id, "version": c["version"], **FILTERS.get(view, {})}
    if month:
        query["month"] = month
    if service:
        query["service"] = service
    if structure:
        query["structure"] = {"$in": [r for r in await get_db().commission_check_rows.distinct("structure", {"check_id": check_id, "version": c["version"]})
                                      if r and norm(r) == structure]}
    if q and q.strip():
        rx = {"$regex": re.escape(q.strip()), "$options": "i"}
        query["$or"] = [{"customer_no": rx}, {"name": rx}, {"offer": rx}]
    rows = get_db().commission_check_rows
    return {"total": await rows.count_documents(query), "items": await rows.find(query, {"_id": 0}).sort("n", 1).to_list(limit)}


async def _all_rows(check: dict) -> list[dict]:
    return await get_db().commission_check_rows.find({"check_id": check["id"], "version": check["version"]}, {"_id": 0}).sort("n", 1).to_list(None)


class RecalcIn(BaseModel):
    tariffs: dict[str, MonthTariffs] = {}


@router.post("/commission-checks/{check_id}/recalculate")
async def recalculate(check_id: str, body: RecalcIn, user: dict = Depends(get_current_user)):
    c = await _load_check(check_id, user, "manage_commissions")
    db = get_db()
    result, computed = await _calculate(c["company_id"], await _all_rows(c), c["months"], body.tariffs, c.get("production_rows"))
    version = await _save_rows(check_id, c["company_id"], result["rows"])
    await db.commission_checks.update_one({"id": check_id}, {"$set": {**computed, "version": version}})
    await db.commission_check_rows.delete_many({"check_id": check_id, "version": {"$ne": version}})
    await audit.log(user, "controllo_provvigioni", c["company_id"], f"Ricalcolato {cc.period_key(c)}")
    return {**c, **computed, "version": version}


@router.delete("/commission-checks/{check_id}")
async def delete_check(check_id: str, user: dict = Depends(get_current_user)):
    c = await _load_check(check_id, user, "manage_commissions")
    await _hide("commission_checks", check_id, user)
    await audit.log(user, "controllo_provvigioni", c["company_id"], f"Eliminato {cc.period_key(c)}")
    return {"ok": True}


@router.get("/commission-checks/{check_id}/export")
async def export(check_id: str, what: str = "strutture", structure: str | None = None, user: dict = Depends(get_current_user)):
    """what=strutture: un Excel (structure) o lo ZIP di tutti; what=differenze: rapporto interno;
    what=rendicontazione: il file del committente con la colonna Struttura."""
    c = await _load_check(check_id, user, "view_commissions")
    rows = await _all_rows(c)
    mime = XLSX
    if what == "differenze":
        name, data = f"controllo_{cc.period_key(c)}.xlsx", await run_in_threadpool(cc.report_xlsx, c, rows)
    elif what == "rendicontazione":
        if not c.get("master_files"):
            raise HTTPException(400, "Per questo controllo il file della Rendicontazione non è stato conservato: ripeti il controllo.")
        try:
            files = [(f, await run_in_threadpool(storage.get_object, f["path"])) for f in c["master_files"]]
        except Exception:
            log.exception("Rendicontazione non recuperata")
            raise HTTPException(502, "L'archivio dei file non risponde. Riprova tra poco.")
        name, data = f"rendicontazione_con_strutture_{cc.period_key(c)}.xlsx", await run_in_threadpool(cc.master_xlsx, c, files, rows)
    elif structure:
        s = next((s for s in c["structures"] if s["key"] == structure), None)
        if not s:
            raise HTTPException(404, "Struttura non trovata.")
        mine = [r for r in rows if norm(r["structure"]) == structure]
        name, data = f"{cc.slug(s['name'])}_{cc.period_key(c)}.xlsx", await run_in_threadpool(cc.structure_xlsx, c, s, mine)
    else:
        if not any(s["paid"] or s.get("m6") for s in c["structures"]):
            raise HTTPException(400, "Nessuna struttura ha attivazioni pagate.")
        mime = "application/zip"
        name, data = f"strutture_{cc.period_key(c)}.zip", await run_in_threadpool(cc.structures_zip, c, rows)
    await audit.log(user, "export", c["company_id"], name)
    return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}"'})
