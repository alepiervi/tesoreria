"""Controllo incrociato tra Rendicontazione e Daily, tabelle delle soglie e gruppi di strutture."""
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .. import audit
from ..db import get_db
from ..deps import get_current_user
from ..integrations.ai import get_ai
from ..services import commission_check as cc
from ..services.commissions import CommissionError, norm
from ..utils import new_id, now_iso, to_cents
from .commissions import _company, _mapping, _month, _read
from .common import load

router = APIRouter(tags=["commission-checks"])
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
    base: str = "0"
    tiers: list[TierIn] = []


class TariffIn(BaseModel):
    kind: str
    name: str
    valid_from: str
    valid_to: str | None = None
    per_offer: bool = False
    rows: list[TariffRowIn]
    note: str = ""


def _tariff_doc(body: TariffIn) -> dict:
    if body.kind not in {"committente", "strutture"}:
        raise HTTPException(400, "Tipo di tabella non valido.")
    if not body.name.strip():
        raise HTTPException(400, "Indica un nome.")
    _month(body.valid_from)
    if body.valid_to and _month(body.valid_to) < body.valid_from:
        raise HTTPException(400, "Il mese finale viene prima di quello iniziale.")
    rows, seen = [], set()
    for r in body.rows:
        if norm(r.offer) in seen:
            raise HTTPException(400, f"L'offerta «{r.offer or 'tutte'}» è ripetuta.")
        seen.add(norm(r.offer))
        try:
            base = to_cents(r.base or "0") if body.kind == "committente" else 0
            tiers = [{"min": t.min, "amount_cents": to_cents(t.amount or "0")} for t in r.tiers]
        except ValueError:
            raise HTTPException(400, "Ci sono importi non validi.")
        if base < 0 or any(t["min"] < 1 or t["amount_cents"] < 0 for t in tiers):
            raise HTTPException(400, "Le soglie partono da 1 e gli importi non possono essere negativi.")
        if len({t["min"] for t in tiers}) != len(tiers):
            raise HTTPException(400, "La stessa soglia è ripetuta.")
        if body.kind == "strutture" and not tiers:
            raise HTTPException(400, "Ogni riga deve avere almeno una soglia.")
        rows.append({"offer": r.offer.strip(), "base_cents": base, "tiers": sorted(tiers, key=lambda t: t["min"])})
    if not rows:
        raise HTTPException(400, "Aggiungi almeno una riga.")
    return {"kind": body.kind, "name": body.name.strip(), "valid_from": body.valid_from, "valid_to": body.valid_to or None,
            "per_offer": body.per_offer, "rows": rows, "note": body.note.strip()}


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


@router.post("/companies/{company_id}/commission-tariffs/read-pdf")
async def read_gare_pdf(company_id: str, file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    """Bozza delle gare letta dal PDF: non viene salvata, la conferma l'utente."""
    await _company(company_id, user, "manage_commissions")
    data = await _read(file)
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "Il file non è un PDF.")
    ai = get_ai()
    try:
        result = await ai.read_document(data, "application/pdf", cc.GARE_PROMPT) if ai else None
    except RuntimeError as e:
        raise HTTPException(400, f"{e} Puoi inserire le gare a mano.")
    draft = cc.draft_from_ai(result) if isinstance(result, dict) else None
    if not draft or not draft["rows"]:
        raise HTTPException(400, "Non sono riuscito a leggere le soglie dal PDF: inseriscile a mano.")
    return draft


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

async def _tariff(company_id: str, tariff_id: str | None, kind: str) -> dict | None:
    if not tariff_id:
        return None
    t = await get_db().commission_tariffs.find_one({"id": tariff_id, "company_id": company_id, "kind": kind, "deleted_at": None}, {"_id": 0})
    if not t:
        raise HTTPException(400, "La tabella scelta non esiste più.")
    return t


async def _calculate(company_id: str, raw: list[dict], gara_id: str | None, table_id: str | None) -> tuple[dict, dict]:
    gara = await _tariff(company_id, gara_id, "committente")
    table = await _tariff(company_id, table_id, "strutture")
    settings = await get_db().commission_settings.find_one({"company_id": company_id}) or {}
    groups = settings.get("structure_groups") or []
    result = await run_in_threadpool(cc.compute, raw, gara, table, groups)
    return result, {"gara": gara, "table": table, "groups": groups, "structures": result["structures"], "summary": result["summary"]}


async def _save_rows(check_id: str, company_id: str, rows: list[dict]) -> str:
    """Le righe hanno una versione: chi legge non vede mai un ricalcolo a metà."""
    version = new_id()
    docs = [{**r, "check_id": check_id, "company_id": company_id, "version": version, "n": i} for i, r in enumerate(rows)]
    db = get_db()
    for i in range(0, len(docs), 1000):
        await db.commission_check_rows.insert_many(docs[i:i + 1000])
    return version


@router.post("/companies/{company_id}/commission-checks")
async def create_check(company_id: str, month: str = Form(...), master: UploadFile = File(...), daily: UploadFile = File(...),
                       gara_id: str | None = Form(None), table_id: str | None = Form(None), master_mapping: str | None = Form(None),
                       daily_mapping: str | None = Form(None), review: bool = Form(False), user: dict = Depends(get_current_user)):
    await _company(company_id, user, "manage_commissions")
    month = _month(month)
    db = get_db()
    settings = await db.commission_settings.find_one({"company_id": company_id}) or {}
    parsed = {}
    try:
        for kind, file, mapping in (("master", master, master_mapping), ("daily", daily, daily_mapping)):
            parsed[kind] = await run_in_threadpool(cc.read_file, kind, file.filename or f"{kind}.xlsx", await _read(file), _mapping(mapping),
                                                   settings.get(f"check_{kind}_mapping"), review)
            if parsed[kind].get("needs_mapping"):
                return parsed[kind]
    except CommissionError as e:
        raise HTTPException(400, str(e))
    raw, stats = cc.merge(parsed["master"]["records"], parsed["daily"]["records"])
    if stats["unreadable"]:
        raise HTTPException(400, f"Nella Rendicontazione ci sono {len(stats['unreadable'])} importi non leggibili (clienti "
                                 f"{', '.join(stats['unreadable'][:5])}): controlla il file o le colonne scelte.")
    if not any(r["payments"] for r in raw) or not any(r["daily_count"] for r in raw):
        raise HTTPException(400, "In uno dei due file non ci sono codici cliente validi: controlla le colonne scelte.")
    result, computed = await _calculate(company_id, raw, gara_id, table_id)
    await db.commission_settings.update_one({"company_id": company_id}, {"$set": {
        "company_id": company_id, "check_master_mapping": parsed["master"]["mapping"], "check_daily_mapping": parsed["daily"]["mapping"]}}, upsert=True)
    doc = {"id": new_id(), "company_id": company_id, "month": month, "master_file": master.filename, "daily_file": daily.filename,
           "stats": stats, "mappings": {k: v["mapping"] for k, v in parsed.items()}, **computed, "at": now_iso(),
           "by_name": user.get("name") or user["email"]}
    doc["version"] = await _save_rows(doc["id"], company_id, result["rows"])
    await db.commission_checks.insert_one(dict(doc))
    await audit.log(user, "controllo_provvigioni", company_id, month, {"pagate": doc["summary"]["paid"], "differenze": doc["summary"]["different"]})
    return doc


@router.get("/companies/{company_id}/commission-checks")
async def list_checks(company_id: str, user: dict = Depends(get_current_user)):
    await _company(company_id, user, "view_commissions")
    return await get_db().commission_checks.find({"company_id": company_id, "deleted_at": None}, {
        "_id": 0, "id": 1, "month": 1, "at": 1, "by_name": 1, "master_file": 1, "daily_file": 1}).sort("at", -1).to_list(200)


@router.get("/commission-checks/{check_id}")
async def get_check(check_id: str, user: dict = Depends(get_current_user)):
    return await _load("commission_checks", check_id, user, "view_commissions")


FILTERS = {"pagate": {"status": "pagata"}, "differenze": {"different": True}, "non_pagate": {"status": "non_pagata"},
           "solo_master": {"status": "solo_master"}, "verificare": {"issues": {"$ne": []}}, "tutte": {}}


@router.get("/commission-checks/{check_id}/rows")
async def check_rows(check_id: str, view: str = "tutte", structure: str | None = None, q: str | None = None,
                     limit: int = Query(100, ge=1, le=2000), user: dict = Depends(get_current_user)):
    c = await _load("commission_checks", check_id, user, "view_commissions")
    query = {"check_id": check_id, "version": c["version"], **FILTERS.get(view, {})}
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
    gara_id: str | None = None
    table_id: str | None = None


@router.post("/commission-checks/{check_id}/recalculate")
async def recalculate(check_id: str, body: RecalcIn, user: dict = Depends(get_current_user)):
    c = await _load("commission_checks", check_id, user, "manage_commissions")
    db = get_db()
    result, computed = await _calculate(c["company_id"], await _all_rows(c), body.gara_id, body.table_id)
    version = await _save_rows(check_id, c["company_id"], result["rows"])
    await db.commission_checks.update_one({"id": check_id}, {"$set": {**computed, "version": version}})
    await db.commission_check_rows.delete_many({"check_id": check_id, "version": {"$ne": version}})
    await audit.log(user, "controllo_provvigioni", c["company_id"], f"Ricalcolato {c['month']}")
    return {**c, **computed, "version": version}


@router.delete("/commission-checks/{check_id}")
async def delete_check(check_id: str, user: dict = Depends(get_current_user)):
    c = await _load("commission_checks", check_id, user, "manage_commissions")
    await _hide("commission_checks", check_id, user)
    await audit.log(user, "controllo_provvigioni", c["company_id"], f"Eliminato {c['month']}")
    return {"ok": True}


@router.get("/commission-checks/{check_id}/export")
async def export(check_id: str, what: str = "strutture", structure: str | None = None, user: dict = Depends(get_current_user)):
    """what=strutture: un Excel (structure) o lo ZIP di tutti; what=differenze: rapporto interno."""
    c = await _load("commission_checks", check_id, user, "view_commissions")
    rows = await _all_rows(c)
    mime = XLSX
    if what == "differenze":
        name, data = f"controllo_{c['month']}.xlsx", await run_in_threadpool(cc.report_xlsx, c, rows)
    elif structure:
        s = next((s for s in c["structures"] if s["key"] == structure), None)
        if not s:
            raise HTTPException(404, "Struttura non trovata.")
        mine = [r for r in rows if norm(r["structure"]) == structure]
        name, data = f"{cc.slug(s['name'])}_{c['month']}.xlsx", await run_in_threadpool(cc.structure_xlsx, c, s, mine)
    else:
        if not any(s["paid"] for s in c["structures"]):
            raise HTTPException(400, "Nessuna struttura ha attivazioni pagate.")
        mime = "application/zip"
        name, data = f"strutture_{c['month']}.zip", await run_in_threadpool(cc.structures_zip, c, rows)
    await audit.log(user, "export", c["company_id"], name)
    return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}"'})
