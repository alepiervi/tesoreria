"""Controllo incrociato: Rendicontazione del committente (master) contro il nostro Daily, per codice cliente."""
import io
import re
import zipfile
from collections import defaultdict

from ..utils import to_cents
from .commissions import CommissionError, _header_score, _text, detect, guess_status, norm, norm_code, records
from .statements import StatementError, _table_from_csv, _table_from_html, detect_format, parse_date_any

MAX_ROWS = 50_000
SERVICES = {"F": "Fisso", "M": "Mobile", "L": "Luce", "G": "Gas"}
FAMILY = {"F": "Telefonia", "M": "Telefonia", "L": "Energia", "G": "Energia"}

MASTER_FIELDS = {
    "codice_cliente": ("Codice cliente", True, ["codice cliente", "cod cliente", "customer no", "customer number", "customer id", "id cliente",
                                                 "numero cliente", "account"]),
    "tipo": ("Tipo di compenso", False, ["tipo compenso", "tipologia compenso", "tipo di compenso", "tipo provvigione", "voce compenso",
                                          "descrizione compenso", "voce", "causale", "tipologia"]),
    "compenso_base": ("Compenso base (se ha una colonna sua)", False, ["compenso base", "importo base", "gettone base"]),
    "compenso_obiettivo": ("Compenso ad obiettivo (se ha una colonna sua)", False, [
        "compenso ad obiettivo", "compenso a obiettivo", "compenso obiettivo", "importo obiettivo", "compenso gara", "premio gara"]),
    "importo": ("Importo", False, ["importo", "importo compenso", "compenso", "importo provvigione", "provvigione", "totale compenso",
                                   "importo totale", "totale", "valore"]),
    "offerta": ("Offerta", False, ["offerta", "prodotto", "piano", "pacchetto", "servizio", "offer"]),
    "cliente": ("Nome cliente", False, ["cliente", "ragione sociale", "nominativo", "nome cliente", "intestatario"]),
    "mese": ("Mese o data del pagamento", False, ["mese pagamento", "data pagamento", "mese liquidazione", "data liquidazione",
                                                   "mese rendicontazione", "data rendicontazione", "mese rendiconto", "mese"]),
}
DAILY_FIELDS = {
    "codice_cliente": ("Customer no", True, ["customer no", "customer n", "customer number", "customer nr", "codice cliente", "cod cliente",
                                             "customer id", "numero cliente"]),
    "struttura": ("Struttura", True, ["struttura", "nome struttura", "ragione sociale struttura", "agenzia", "punto vendita", "dealer",
                                      "nome dealer", "partner", "venditore"]),
    "cliente": ("Nome cliente", False, ["cliente", "nominativo", "nome cliente", "customer name", "ragione sociale", "intestatario"]),
    "offerta": ("Offerta", False, ["offerta", "prodotto", "piano", "pacchetto", "servizio", "offer", "product"]),
    "stato": ("Stato", False, ["stato", "status", "esito", "stato attivazione", "stato pratica"]),
    "data": ("Data di attivazione", False, ["data attivazione", "activation date", "data attivo", "data"]),
}
MONTH_NAMES = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"]
AMOUNT_FIELDS = ("importo", "compenso_base", "compenso_obiettivo")


# ------------------------------------------------------------------ lettura dei file

def _sheets(filename: str, data: bytes) -> list[tuple[str, list[list]]]:
    try:
        fmt = detect_format(filename, data)
        if fmt == "xlsx":
            from openpyxl import load_workbook
            try:
                wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            except Exception:
                raise CommissionError(f"{filename}: il file Excel non si apre.")
            return [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
        if fmt == "xls":
            import xlrd
            try:
                wb = xlrd.open_workbook(file_contents=data)
            except Exception:
                raise CommissionError(f"{filename}: il file Excel non si apre.")
            return [(sh.name, [[xlrd.xldate_as_datetime(c.value, wb.datemode) if c.ctype == xlrd.XL_CELL_DATE and c.value >= 61 else c.value
                                for c in sh.row(i)] for i in range(sh.nrows)]) for sh in wb.sheets()]
        if fmt == "html":
            return [("", _table_from_html(data))]
        if fmt == "csv":
            return [("", _table_from_csv(data))]
    except StatementError as e:
        raise CommissionError(str(e))
    raise CommissionError(f"{filename}: serve un file Excel o CSV.")


def sheet_service(name: str) -> str | None:
    """F_1 fisso, M_1 mobile, L_1 luce, G_1 gas."""
    m = re.fullmatch(r"\s*([FMLG])[\s_-]*1\s*", name, re.I)
    return m[1].upper() if m else None


def read_file(kind: str, filename: str, data: bytes, mappings: dict[str, dict] | None = None, saved: dict[str, dict] | None = None,
              review: bool = False, need_month: bool = False) -> dict:
    """Legge i fogli dei servizi (o il foglio principale, se non ci sono).

    Restituisce {tables: [{service, records, mapping, place}], ignored} oppure la richiesta di indicare le colonne di un foglio."""
    fields = MASTER_FIELDS if kind == "master" else DAILY_FIELDS
    mappings, saved = mappings or {}, dict(saved or {})
    sheets, numbers = [], {}
    for name, t in _sheets(filename, data):
        kept = [(i, ["" if c is None else c for c in r]) for i, r in enumerate(t) if any(str(c if c is not None else "").strip() for c in r)]
        if len(kept) > 1:
            sheets.append((name, [r for _, r in kept]))
            numbers[name] = [i for i, _ in kept]
    if not sheets:
        raise CommissionError(f"{filename}: il file è vuoto o ha solo l'intestazione.")
    chosen = [(sheet_service(name), name, rows) for name, rows in sheets if sheet_service(name)]
    ignored = [name for name, _ in sheets if not sheet_service(name)] if chosen else []
    if not chosen:
        known = {h for h in ((mappings.get("") or saved.get("") or {}).values()) if h}
        name, rows = max(sheets, key=lambda s: max(_header_score(r, fields) + 3 * len(known & {str(c).strip() for c in r}) for r in s[1][:15]))
        chosen = [(None, name, rows)]
    if sum(len(rows) for _, _, rows in chosen) > MAX_ROWS:
        raise CommissionError(f"{filename}: troppe righe (massimo 50.000).")
    tables, confirmed = [], []
    for service, name, rows in chosen:
        key = service or ""
        mapping = mappings.get(key)
        cells = [{str(c).strip() for c in r} for r in rows[:15]]
        if not mapping:  # fogli con le stesse colonne: basta indicarle una volta
            mapping = next((m for m in confirmed if any({h for h in m.values() if h} <= c for c in cells)), None)
        previous = saved.get(key) or next(iter(saved.values()), None)
        out = _read_table(kind, f"{filename} ({name})" if service else filename, rows, fields, mapping, previous, review, need_month)
        if out.get("needs_mapping"):
            return {**out, "service": key, "sheet": name if service else ""}
        if mapping:
            confirmed.append(mapping)
        saved[key] = out["mapping"]
        header = numbers[name][out.pop("header_idx")]
        last_col = max(i for r in rows for i, c in enumerate(r) if str(c).strip())
        place = {"title": name, "service": service, "header": header, "code_col": out.pop("code_col"), "last_row": numbers[name][-1], "last_col": last_col}
        tables.append({"service": service, "place": place, **out})
    return {"tables": tables, "ignored": ignored}


def _read_table(kind: str, label: str, rows: list[list], fields: dict, mapping: dict | None, saved: dict | None, review: bool, need_month: bool) -> dict:
    known = {h for h in ((mapping or saved or {}).values()) if h}
    idx, headers, proposed = detect(rows, fields, mapping or saved)
    exact = mapping or (saved if known and known <= set(headers) else None)
    if re.search(r"attivaz|competenz", norm(proposed.get("mese") or "")):
        proposed["mese"] = None  # può non essere il mese di pagamento: lo sceglie l'utente
    if exact:
        proposed = {k: (exact[k] if exact[k] in headers else None) if k in exact else proposed[k] for k in fields}
    required = [k for k, v in fields.items() if v[1] or (k == "mese" and need_month)]
    missing = [fields[k][0] for k in required if not proposed.get(k)]
    if kind == "master" and not any(proposed.get(k) for k in AMOUNT_FIELDS):
        missing.append("Importo")
        if mapping:
            raise CommissionError(f"{label}: indica almeno una colonna con gli importi (Importo, Compenso base o Compenso ad obiettivo).")
    if missing or (review and not mapping):
        return {"needs_mapping": True, "which": kind, "headers": headers, "mapping": proposed, "missing": missing,
                "sample": [[_text(c) for c in r] for r in rows[idx + 1: idx + 6]], "fields": {k: v[0] for k, v in fields.items()},
                "required": required}
    code_col = {h: i for i, h in enumerate(headers)}[proposed["codice_cliente"]]
    return {"records": records(rows, idx, headers, proposed), "mapping": proposed, "header_idx": idx, "code_col": code_col}


def parse_month(value, months: list[str]) -> str | None:
    """Legge date, «11/2026», «Novembre 2026», «nov-26», 202611. Se manca l'anno vale solo quando nel periodo non è ambiguo."""
    if value in (None, ""):
        return None
    d = parse_date_any(value)
    if d:
        return d[:7]
    n = norm(str(int(value)) if isinstance(value, float) and value.is_integer() else value)
    m = re.fullmatch(r"(20\d{2})\s?(0?[1-9]|1[0-2])", n)
    if m:
        return f"{m[1]}-{int(m[2]):02d}"
    m = re.fullmatch(r"(0?[1-9]|1[0-2])(?:\s?(20\d{2})|\s(\d{2}))?", n)
    if m:
        num, year = int(m[1]), m[2] or (m[3] and f"20{m[3]}")
    else:
        m = re.fullmatch(r"([a-z]{3,})\s?(20\d{2}|\d{2})?", n)
        num = next((i for i, name in enumerate(MONTH_NAMES, 1) if m and name.lower().startswith(m[1])), None)
        year = m and m[2] and (m[2] if len(m[2]) == 4 else f"20{m[2]}")
    if not num:
        return None
    if year:
        return f"{year}-{num:02d}"
    hits = [x for x in months if int(x[5:]) == num]
    return hits[0] if len(hits) == 1 else None


def month_label(m: str) -> str:
    return f"{MONTH_NAMES[int(m[5:]) - 1]} {m[:4]}"


def period_key(check: dict) -> str:
    months = check["months"]
    return months[0] if len(months) == 1 else f"{months[0]}_{months[-1]}"


def _cents(value) -> int:
    if isinstance(value, (int, float)):
        return round(value * 100)
    return to_cents(value)


def _kind_of(text: str) -> str:
    n = norm(text)
    if re.search(r"obiettiv|\bgar[ae]\b|target|premi|bonus|sogli", n):
        return "objective"
    if re.search(r"\bbase\b|gettone|attivazion", n):
        return "base"
    return "other"


def _code(value) -> str:
    c = norm_code(value)
    return c if any(ch.isdigit() for ch in c) else ""


def guess_service(offers: list[str]) -> str | None:
    text = norm(" ".join(offers))
    hits = {k for k, rx in (("L", r"\bluce\b|elettric|\bpower\b"), ("G", r"\bgas\b"), ("M", r"mobil|\bsim\b"), ("F", r"\bfiss[oa]\b|fibra|\bfwa\b|\bftth\b|\badsl\b"))
            if re.search(rx, text)}
    return hits.pop() if len(hits) == 1 else None


def _join(paid: dict, ours: dict) -> list[tuple]:
    """Abbina i servizi di uno stesso codice: [(servizio, pagamenti, daily, servizio diverso nel Daily)]."""
    out, used = [], set()
    for s in [s for s in paid if s in ours]:
        out.append((s, paid[s], ours[s], None))
        used.add(s)
    for s, p in ((s, p) for s, p in paid.items() if s not in ours):
        def rank(k):
            return (k is not None, s is not None and FAMILY.get(k) != FAMILY[s], k in used)
        # un pagamento va alla struttura del codice anche se nel Daily il servizio è un altro
        pool = [k for k in ours if p["payments"] or (k not in used and not rank(k)[1])]
        if not pool:
            out.append((s, p, None, None))
            continue
        k = min(pool, key=rank)
        if k is None or not rank(k)[1]:
            used.add(k)
        out.append((s or k, p, ours[k], SERVICES[k] if s and k else None))
    out += [(k, None, d, None) for k, d in ours.items() if k not in used]
    return out


def merge(masters: list[tuple], dailies: list[tuple], months: list[str]) -> tuple[list[dict], dict]:
    """Una riga per codice cliente e servizio, con la somma dei pagamenti del periodo.

    masters: (righe, mese del file, servizio); senza mese si legge dalla colonna «mese» di ogni riga.
    dailies: (righe, numero del file, servizio)."""
    stats = {"master_rows": sum(len(m[0]) for m in masters), "daily_rows": sum(len(d[0]) for d in dailies), "master_skipped": 0,
             "daily_skipped": 0, "unreadable": [], "unreadable_months": [], "outside": 0}
    paid: dict[str, dict] = defaultdict(dict)
    ours: dict[str, dict] = defaultdict(dict)
    for rows, file_no, service in dailies:
        for r in rows:
            code = _code(r.get("codice_cliente"))
            if not code:
                stats["daily_skipped"] += 1
                continue
            d = ours[code].setdefault(service, {"shown": _text(r["codice_cliente"]), "name": "", "date": None, "structures": {}, "offers": [],
                                                "statuses": [], "files": defaultdict(int)})
            d["files"][file_no] += 1
            d["name"] = d["name"] or _text(r.get("cliente"))
            d["date"] = d["date"] or parse_date_any(r.get("data"))
            name = _text(r.get("struttura"))
            if norm(name):
                d["structures"].setdefault(norm(name), name)
            for key, value in (("offers", _text(r.get("offerta"))), ("statuses", _text(r.get("stato")))):
                if value and value not in d[key]:
                    d[key].append(value)
    for rows, fixed, service in masters:
        for r in rows:
            code = _code(r.get("codice_cliente"))
            if not code:
                stats["master_skipped"] += 1
                continue
            shown = _text(r["codice_cliente"])
            month = fixed or parse_month(r.get("mese"), months)
            if not month:
                stats["unreadable_months"].append(shown)
                continue
            try:
                if r.get("compenso_base") not in (None, "") or r.get("compenso_obiettivo") not in (None, ""):
                    amounts = {"base": _cents(r.get("compenso_base") or 0), "objective": _cents(r.get("compenso_obiettivo") or 0)}
                else:
                    amounts = {_kind_of(_text(r.get("tipo"))): _cents(r.get("importo") or 0)}
            except ValueError:
                stats["unreadable"].append(shown)
                continue
            p = paid[code].setdefault(service, {"shown": shown, "name": "", "offers": [], "payments": 0, "base": 0, "objective": 0, "other": 0,
                                                "paid_in": defaultdict(int), "outside": defaultdict(int)})
            if month not in months:
                stats["outside"] += 1
                p["outside"][month] += sum(amounts.values())
                continue
            p["name"] = p["name"] or _text(r.get("cliente"))
            p["payments"] += 1
            p["paid_in"][month] += sum(amounts.values())
            for k, v in amounts.items():
                p[k] += v
            offer = _text(r.get("offerta"))
            if offer and offer not in p["offers"]:
                p["offers"].append(offer)
    with_services = any(t[2] for t in [*masters, *dailies])
    out = []
    for code in dict.fromkeys([*ours, *paid]):
        for service, p, d, other in _join(paid.get(code, {}), ours.get(code, {})):
            if not d and not p["payments"]:
                continue
            p, d = p or {}, d or {}
            offers = d.get("offers", [])
            # lo stesso cliente in due Daily, o con più servizi in un Daily senza fogli, non è un doppione
            count = max(d["files"].values()) if d else 0
            if count > 1 and None in ours.get(code, {}) and count <= len(paid.get(code, {})):
                count = 1
            out.append({
                "code": code, "service": service or (guess_service(offers) if with_services else None), "daily_service": other,
                "customer_no": d.get("shown") or p["shown"], "name": d.get("name") or p.get("name", ""), "offers": offers,
                "master_offers": p.get("offers", []), "structures": list(d.get("structures", {}).values()), "statuses": d.get("statuses", []),
                "date": d.get("date"), "daily_count": count, "payments": p.get("payments", 0),
                **{k: p.get(k, 0) for k in ("base", "objective", "other")},
                "pay_months": sorted(m for m, v in p.get("paid_in", {}).items() if v > 0),
                "outside_months": sorted(m for m, v in p.get("outside", {}).items() if v > 0)})
    return out, stats


# ------------------------------------------------------------------ calcolo

def services_label(services: list[str] | None) -> str:
    s = set(services or [])
    if not s or s == set(SERVICES):
        return ""
    for family in ("Energia", "Telefonia"):
        if s == {k for k, f in FAMILY.items() if f == family}:
            return family
    return " e ".join(v for k, v in SERVICES.items() if k in s)


def _pick(tariffs: list[dict], service: str | None, offers: list[str]) -> tuple[dict | None, int | None, str | None]:
    """(tabella, riga, problema). Vince l'offerta più precisa, poi il servizio; una riga senza offerta vale per tutte."""
    fits = [t for t in tariffs if not t.get("services") or not service or service in t["services"]]
    if not fits:
        return None, None, "nessuna"
    scored = []
    for t in fits:
        for i, r in enumerate(t["rows"]):
            m, rs = norm(r.get("offer")), r.get("service")
            if (not m or any(m in norm(o) for o in offers)) and (not rs or not service or rs == service):
                scored.append(((len(m), bool(rs and service), bool(t.get("services") and service)), t, i))
    if not scored:
        return (fits[0] if len(fits) == 1 else None), None, "offerta"
    top = max(s[0] for s in scored)
    best = [s for s in scored if s[0] == top]
    if any(s[1] is not best[0][1] for s in best):
        return None, None, "dubbio"
    return best[0][1], best[0][2], None


def _count_key(t: dict, row: int | None, service: str | None) -> tuple | None:
    """Quali attivazioni si sommano per la soglia: tutta la gara, il servizio o la singola riga."""
    by = t.get("count_by") or ("row" if t.get("per_offer") else "total")
    if by == "service":
        return t.get("id"), service, SERVICES.get(service, "")
    if by == "row":
        if row is None:
            return None
        r = t["rows"][row]
        return t.get("id"), row, r.get("offer") or SERVICES.get(r.get("service"), "") or services_label(t.get("services"))
    return t.get("id"), "*", services_label(t.get("services"))


def _tier(row: dict, count: int) -> dict | None:
    reached = [t for t in row["tiers"] if count >= t["min"]]
    return max(reached, key=lambda t: t["min"]) if reached else None


PROBLEMS = {"nessuna": "nessuna valida per {who}", "offerta": "offerta non trovata", "dubbio": "più di una possibile, servizio o offerta non chiari"}


def compute(raw: list[dict], months: list[str], tariffs: dict[str, dict], groups: list[dict]) -> dict:
    """tariffs: {mese: {gare: [...], tables: [...]}}. Un'attivazione conta una volta sola, nel primo mese in cui è stata pagata."""
    any_gara = any(t["gare"] for t in tariffs.values())
    any_table = any(t["tables"] for t in tariffs.values())
    group_of = {norm(m): g["name"] for g in groups for m in g["members"]}
    rows, gara_count, unit_count, unit_total = [], defaultdict(int), defaultdict(int), defaultdict(int)
    for x in raw:
        r = {**x, "issues": [], "service": x.get("service")}
        offers = x["offers"] or x["master_offers"]
        r["offer"] = ", ".join(offers)
        r["paid_cents"] = x["base"] + x["objective"] + x["other"]
        r["structure"] = x["structures"][0] if len(x["structures"]) == 1 else None
        states = {guess_status(s) for s in x["statuses"]}
        inactive = bool(states) and states <= {"ko", "cessata", "in_lavorazione"}
        if r["paid_cents"] > 0:
            r["status"] = "pagata" if x["daily_count"] else "solo_master"
        elif not x["daily_count"]:
            r["status"] = "solo_master"
        else:
            r["status"] = "non_attesa" if inactive and not x["payments"] else "non_pagata"
        if len(x["structures"]) > 1:
            r["issues"].append("Nel Daily compare con più strutture: " + ", ".join(x["structures"]))
        elif x["daily_count"] and not x["structures"]:
            r["issues"].append("Nel Daily manca la struttura")
        if x["daily_count"] > 1:
            r["issues"].append(f"Compare {x['daily_count']} volte nel Daily: conta come una sola attivazione")
        if x.get("daily_service"):
            r["issues"].append(f"Nel Daily è in {x['daily_service']}, nella Rendicontazione in {SERVICES[r['service']]}: conta come {SERVICES[r['service']]}")
        if r["status"] == "pagata" and inactive:
            r["issues"].append(f"Pagata, ma nel Daily risulta «{', '.join(x['statuses'])}»")
        if x["payments"] and r["paid_cents"] <= 0:
            r["issues"].append("È nella Rendicontazione ma con importo zero o negativo")
        pay_months = x.get("pay_months") or []
        r["pay_month"] = (pay_months[0] if pay_months else months[-1]) if r["paid_cents"] > 0 else None
        active_in = (x["date"] or "")[:7]
        r["month"] = r["pay_month"] or (active_in if active_in in months else months[-1])
        if len(pay_months) > 1:
            r["issues"].append(f"Pagata in più mesi ({', '.join(map(month_label, pay_months))}): conta una sola volta, in {month_label(pay_months[0])}")
        if x.get("outside_months"):
            r["issues"].append(f"Ha pagamenti anche fuori dal periodo scelto: {', '.join(map(month_label, x['outside_months']))}")
        chosen = tariffs[r["month"]]
        r["_gara"], r["_table"] = _pick(chosen["gare"], r["service"], offers), _pick(chosen["tables"], r["service"], offers)
        r["_gkey"], r["_tkey"] = (_count_key(t[0], t[1], r["service"]) if t[0] else None for t in (r["_gara"], r["_table"]))
        r["gara"] = r["_gara"][0]["name"] if r["_gara"][0] else None
        r["_unit"] = norm(group_of.get(norm(r["structure"])) or r["structure"]) if r["structure"] else None
        if r["paid_cents"] > 0:
            gara_count[(r["month"], r["_gkey"])] += 1
            if r["status"] == "pagata" and r["_unit"]:
                unit_count[(r["_unit"], r["month"], r["_tkey"])] += 1
                unit_total[r["_unit"]] += 1
        rows.append(r)

    structures: dict[str, dict] = {}
    for r in rows:
        r["expected_base"] = r["expected_objective"] = r["expected_cents"] = r["diff_cents"] = r["payout_cents"] = None
        mm = r["month"]
        who = " ".join(filter(None, [SERVICES.get(r["service"]), month_label(mm)]))
        gara, row, problem = r["_gara"]
        if any_gara and problem and (r["status"] == "pagata" or (r["status"] == "non_pagata" and problem != "nessuna")):
            r["issues"].append(f"Importo non controllato. Gara: {PROBLEMS[problem].format(who=who)}")
        if row is not None and r["status"] in {"pagata", "non_pagata"}:
            g = gara["rows"][row]
            tier = _tier(g, gara_count[(mm, r["_gkey"])])
            r["expected_base"] = g["base_cents"]
            r["expected_objective"] = tier["amount_cents"] if tier else 0
            r["expected_cents"] = r["expected_base"] + r["expected_objective"]
            r["diff_cents"] = r["paid_cents"] - r["expected_cents"]
            if r["status"] == "pagata":
                if r["other"]:
                    if r["diff_cents"]:
                        r["issues"].append("Totale pagato diverso dalle gare")
                else:
                    if r["base"] != r["expected_base"]:
                        r["issues"].append("Compenso base diverso dalle gare")
                    if r["objective"] != r["expected_objective"]:
                        r["issues"].append("Compenso ad obiettivo diverso dalle gare")
        r["different"] = r["status"] == "pagata" and r["diff_cents"] is not None and bool(
            r["diff_cents"] or (not r["other"] and r["base"] != r["expected_base"]))
        if r["structure"]:
            s = structures.setdefault(norm(r["structure"]), {
                "key": norm(r["structure"]), "name": r["structure"], "group": group_of.get(norm(r["structure"])), "paid": 0, "unpaid": 0,
                "different": 0, "payout_cents": 0 if any_table else None, "without_amount": 0, "production": unit_total[r["_unit"]],
                "parts": [{"month": m, "label": k[2] if k else "", "paid": 0, "production": n, "payout_cents": 0 if k else None, "_key": k}
                          for (u, m, k), n in sorted(unit_count.items(), key=lambda c: (c[0][1], str(c[0][2]))) if u == r["_unit"]]})
            s["paid"] += r["status"] == "pagata"
            s["unpaid"] += r["status"] == "non_pagata"
            s["different"] += r["different"]
            if r["status"] == "pagata":
                part = next(p for p in s["parts"] if p["month"] == mm and p["_key"] == r["_tkey"])
                part["paid"] += 1
                if any_table:
                    table, row, problem = r["_table"]
                    tier = _tier(table["rows"][row], part["production"]) if row is not None else None
                    if tier:
                        r["payout_cents"] = tier["amount_cents"]
                        r["tier_min"] = tier["min"]
                        s["payout_cents"] += tier["amount_cents"]
                        part["payout_cents"] += tier["amount_cents"]
                    else:
                        s["without_amount"] += 1
                        r["issues"].append(f"Compenso non calcolato. Nostra tabella: {PROBLEMS[problem].format(who=who)}" if problem
                                           else "Soglia minima della struttura non raggiunta")
    for r in rows:
        for k in ("_gara", "_table", "_gkey", "_tkey", "_unit"):
            r.pop(k)
    for s in structures.values():
        for p in s["parts"]:
            p.pop("_key")

    count = lambda st: sum(r["status"] == st for r in rows)  # noqa: E731
    checked = [r for r in rows if r["diff_cents"] is not None]
    summary = {
        "paid": count("pagata"), "unpaid": count("non_pagata"), "not_expected": count("non_attesa"), "only_master": count("solo_master"),
        "different": sum(r["different"] for r in rows), "to_verify": sum(bool(r["issues"]) for r in rows),
        "no_structure": sum(r["status"] == "pagata" and not r["structure"] for r in rows),
        "production": sum(r["paid_cents"] > 0 for r in rows),
        "paid_cents": sum(r["paid_cents"] for r in rows),
        "diff_cents": sum(r["diff_cents"] for r in checked if r["status"] == "pagata"),
        "missing_cents": -sum(r["diff_cents"] for r in checked if r["status"] == "non_pagata"),
        "payout_cents": sum(s["payout_cents"] or 0 for s in structures.values()) if any_table else None}
    return {"rows": rows, "structures": sorted(structures.values(), key=lambda s: s["name"].lower()), "summary": summary}


# ------------------------------------------------------------------ gare dal PDF

GARE_PROMPT = (
    "Questo PDF è una lettera di gara: gli incentivi che un committente (per esempio Fastweb Energia o Fastweb Telefonia) riconosce per le "
    "attivazioni di un mese. Rispondi SOLO con un JSON: "
    '{"gare": [{"nome": "committente e settore, per esempio Fastweb Energia", "dal": "AAAA-MM" o null, "al": "AAAA-MM" o null, '
    '"servizi": ["F", "M", "L", "G"], "conteggio": "totale|servizio|riga", '
    '"righe": [{"offerta": "nome offerta, vuoto se vale per tutte", "servizio": "F|M|L|G" o null, "base": numero, '
    '"soglie": [{"da": intero, "importo": numero}]}], "note": "regole che non rientrano nello schema"}]}. '
    "Servizi: F = fisso, M = SIM mobile, L = luce, G = gas; indica solo quelli trattati. Di solito c'è una sola gara; se la lettera ha soglie "
    "distinte per Energia (L, G) e Telefonia (F, M) crea due gare. "
    "conteggio dice quali attivazioni si sommano per raggiungere la soglia: totale = tutte quelle della gara, servizio = ogni servizio a parte, "
    "riga = ogni offerta a parte. "
    "base = compenso base in euro per ogni attivazione. importo = SOLO il compenso ad obiettivo (l'extra) in euro per ogni attivazione dalla "
    "soglia in su, ESCLUSO il base: se è scritto '+10 euro' riporta 10, non sommare mai il base. Riporta tutte le soglie di tutte le offerte. "
    "Se il documento dà solo un totale che comprende il base, riporta quel totale come importo con base 0 e scrivilo nelle note. "
    "Riporta solo valori scritti nel documento, non inventare e non calcolare. Premi fissi, percentuali, penali e altre condizioni vanno nelle note.")


def drafts_from_ai(data: dict) -> list[dict]:
    def money(v):
        try:
            return max(_cents(v or 0), 0)
        except ValueError:
            return 0

    def month(v):
        return v if isinstance(v, str) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", v) else None

    out = []
    for g in data.get("gare") or []:
        services = [s for s in SERVICES if s in (g.get("servizi") or [])]
        rows = []
        for r in g.get("righe") or []:
            tiers = {int(t["da"]): money(t.get("importo")) for t in r.get("soglie") or [] if str(t.get("da") or "").isdigit() and int(t["da"]) > 0}
            service = r.get("servizio") if r.get("servizio") in (services or SERVICES) else None
            rows.append({"offer": _text(r.get("offerta")), "service": service, "base_cents": money(r.get("base")),
                         "tiers": [{"min": m, "amount_cents": a} for m, a in sorted(tiers.items())]})
        if not rows:
            continue
        start = month(g.get("dal")) or month(g.get("al"))
        out.append({"name": _text(g.get("nome")) or "Gara", "valid_from": start, "valid_to": max(start, month(g.get("al")) or start) if start else None,
                    "services": services, "count_by": {"servizio": "service", "riga": "row"}.get(g.get("conteggio"), "total"),
                    "rows": rows, "note": _text(g.get("note"))})
    return out


# ------------------------------------------------------------------ Excel

def _sheet(wb, title: str, header: list, rows: list[list], widths: list[int], intro: list[list] | None = None):
    from openpyxl.styles import Font, PatternFill
    ws = wb.create_sheet(title)
    for line in [*(intro or []), header, *rows]:
        ws.append(line)
        for c in ws[ws.max_row]:
            if isinstance(c.value, str):
                c.data_type = "s"  # un testo che inizia con = non deve diventare una formula
            elif isinstance(c.value, float):
                c.number_format = "#,##0.00"
    h = len(intro or []) + 1
    for c in ws[h]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="E9EBEE")
    for i, w in enumerate(widths):
        ws.column_dimensions["ABCDEFGHIJKLMNOPQ"[i]].width = w
    ws.freeze_panes = f"A{h + 1}"
    return ws


def _bytes(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _eur(cents: int | None):
    return None if cents is None else cents / 100


def _day(d: str | None) -> str:
    return f"{d[8:10]}/{d[5:7]}/{d[:4]}" if d else ""


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", norm(text)).strip("_") or "struttura"


def structure_xlsx(check: dict, s: dict, rows: list[dict]) -> bytes:
    """File da consegnare alla struttura: solo attivazioni pagate, mai gli importi del committente."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    wb.remove(wb.active)
    with_amount = s["payout_cents"] is not None
    intro = [["Struttura", s["name"]], ["Mese" if len(check["months"]) == 1 else "Periodo", " - ".join(dict.fromkeys(month_label(m) for m in (check["months"][0], check["months"][-1])))], ["Attivazioni pagate", s["paid"]]]
    multi = len(check["months"]) > 1
    who = f"Produzione del gruppo {s['group']}" if s.get("group") else "Produzione"
    if multi or s.get("group") or len(s["parts"]) > 1:
        intro += [[" - ".join(filter(None, [who, p["label"], month_label(p["month"]) if multi else ""])), p["production"]] for p in s["parts"]]
    services = any(r.get("service") for r in rows)
    header = ["Customer no", "Cliente"] + (["Servizio"] if services else []) + ["Offerta", "Data attivazione"] + (["Mese di pagamento"] if multi else []) + (["Soglia raggiunta", "Compenso €"] if with_amount else [])
    body = [[r["customer_no"], r["name"]] + ([SERVICES.get(r.get("service"), "")] if services else []) + [r["offer"], _day(r["date"])]
            + ([month_label(r["pay_month"])] if multi else [])
            + ([f"da {r['tier_min']}" if r.get("tier_min") else "non raggiunta", _eur(r["payout_cents"] or 0)] if with_amount else [])
            for r in rows if r["status"] == "pagata"]
    if with_amount:
        body.append(["Totale", *[""] * (len(header) - 2), _eur(s["payout_cents"])])
    ws = _sheet(wb, "Attivazioni pagate", header, body, [34, 34, 34, 24, 20, 18, 18, 14], [*intro, []])
    if with_amount:
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    return _bytes(wb)


def structures_zip(check: dict, rows: list[dict]) -> bytes:
    by = defaultdict(list)
    for r in rows:
        if r["structure"]:
            by[norm(r["structure"])].append(r)
    buf, used = io.BytesIO(), set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for s in check["structures"]:
            if not s["paid"]:
                continue
            name = slug(s["name"])
            while name in used:
                name += "_2"
            used.add(name)
            z.writestr(f"{name}_{period_key(check)}.xlsx", structure_xlsx(check, s, by[s["key"]]))
    return buf.getvalue()


STATUS_LABELS = {"pagata": "Pagata", "non_pagata": "Non pagata", "non_attesa": "Non attiva nel Daily", "solo_master": "Solo nella Rendicontazione"}


def report_xlsx(check: dict, rows: list[dict]) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    header = ["Customer no", "Cliente", "Struttura", "Servizio", "Gara", "Offerta", "Esito", "Mese di pagamento", "Base pagato €", "Obiettivo pagato €", "Altro pagato €", "Totale pagato €",
              "Base previsto €", "Obiettivo previsto €", "Differenza €", "Da verificare"]
    widths = [18, 30, 26, 12, 24, 30, 24, 20, 14, 16, 14, 14, 14, 16, 14, 70]

    def line(r):
        return [r["customer_no"], r["name"], r["structure"] or ", ".join(r["structures"]), SERVICES.get(r.get("service"), ""), r.get("gara") or "", r["offer"], STATUS_LABELS[r["status"]],
                month_label(r["pay_month"]) if r.get("pay_month") else "", _eur(r["base"]),
                _eur(r["objective"]), _eur(r["other"]), _eur(r["paid_cents"]), _eur(r["expected_base"]), _eur(r["expected_objective"]),
                _eur(r["diff_cents"]), "; ".join(r["issues"])]
    _sheet(wb, "Differenze", header, [line(r) for r in rows if r["different"]], widths)
    _sheet(wb, "Non pagate", header, [line(r) for r in rows if r["status"] == "non_pagata"], widths)
    _sheet(wb, "Solo Rendicontazione", header, [line(r) for r in rows if r["status"] == "solo_master"], widths)
    _sheet(wb, "Tutte", header, [line(r) for r in rows], widths)
    _sheet(wb, "Strutture", ["Struttura", "Gruppo", "Pagate", "Non pagate", "Con differenze", "Produzione per la soglia", "Compenso €"],
           [[s["name"], s["group"] or "", s["paid"], s["unpaid"], s["different"], s["production"], _eur(s["payout_cents"])] for s in check["structures"]],
           [30, 24, 10, 12, 16, 24, 14])
    if len(check["months"]) > 1 or any(len(s["parts"]) > 1 for s in check["structures"]):
        _sheet(wb, "Soglie delle strutture", ["Struttura", "Gruppo", "Mese di pagamento", "Soglia per", "Pagate", "Produzione per la soglia", "Compenso €"],
               [[s["name"], s["group"] or "", month_label(p["month"]), p["label"], p["paid"], p["production"], _eur(p["payout_cents"])]
                for s in check["structures"] for p in s["parts"]], [30, 24, 20, 24, 10, 24, 14])
    return _bytes(wb)


# ------------------------------------------------------------------ Rendicontazione con la colonna Struttura

NOT_FOUND = "Non trovata nel Daily"


def _structure_finder(check: dict, rows: list[dict]):
    names = {s["key"]: s["name"] for s in check["structures"]}
    by_code = defaultdict(list)
    for r in rows:
        if r["daily_count"]:
            by_code[r["code"]].append(r)

    def find(code: str, service: str | None) -> tuple[str, bool]:
        """(testo della cella, abbinamento certo)"""
        found = by_code.get(code, [])
        same = [r for r in found if (r.get("service") == service if service else r["payments"])] or found
        if not same:
            return NOT_FOUND, False
        structures = {norm(s): names.get(norm(s), s) for r in same for s in r["structures"]}
        if not structures:
            return "Senza struttura nel Daily", False
        if len(structures) > 1:
            return "Da verificare: " + " / ".join(structures.values()), False
        return next(iter(structures.values())), True
    return find


def _put(ws, row: int, col: int, value, number_format: str | None = None):
    c = ws.cell(row, col, value)
    if isinstance(value, str):
        c.data_type = "s"
    elif number_format:
        c.number_format = number_format
    return c


def _open_master(name: str, data: bytes, tables: dict[str, list[list]], values_only: bool):
    from openpyxl import Workbook, load_workbook
    if detect_format(name, data) == "xlsx":
        return load_workbook(io.BytesIO(data), data_only=values_only)
    wb = Workbook()
    wb.remove(wb.active)
    for title, table in tables.items():
        ws = wb.create_sheet(title or "Rendicontazione")
        for i, r in enumerate(table, 1):
            for j, v in enumerate(r, 1):
                if v not in (None, ""):
                    _put(ws, i, j, v)
    return wb


def master_xlsx(check: dict, files: list[tuple[dict, bytes]], rows: list[dict]) -> bytes:
    """La Rendicontazione caricata con in più la colonna Struttura. Più file diventano uno solo: i fogli uguali si accodano."""
    from copy import copy
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter, range_boundaries
    find, many = _structure_finder(check, rows), len(files) > 1
    warn = PatternFill("solid", fgColor="FCE4D6")
    out, targets = None, {}
    for meta, data in files:
        tables = dict(_sheets(meta["name"], data))
        wb = _open_master(meta["name"], data, tables, many)
        if out is None:
            out = wb
            if many:
                for ws in [ws for ws in wb.worksheets if ws.title not in {p["title"] or "Rendicontazione" for p in meta["sheets"]}]:
                    wb.remove(ws)
        for p in meta["sheets"]:
            source, table = wb[p["title"] or "Rendicontazione"], tables[p["title"]]
            head = [_text(c) for c in table[p["header"]][:p["last_col"] + 1]]
            key = (p["service"], p["last_col"], tuple(head))
            col = p["last_col"] + 2
            if wb is out:
                ws, shift, start = source, 0, p["header"] + 1
            elif key in targets:
                ws, start = targets[key][0], p["header"] + 1
                shift = targets[key][1] - start
            else:
                ws, shift, start = out.create_sheet(source.title), 0, 0
            if ws is not source:
                for i in range(start, p["last_row"] + 1):
                    for j in range(1, p["last_col"] + 2):
                        c = source.cell(i + 1, j)
                        if c.value is not None:
                            _put(ws, i + 1 + shift, j, c.value, c.number_format)
            if key not in targets or start == 0:
                titles = ["Struttura (dal Daily)" if "struttura" in map(norm, head) else "Struttura"] + (["File di origine"] if many else [])
                for n, title in enumerate(titles):
                    c = _put(ws, p["header"] + 1, col + n, title)
                    if ws is source:
                        c._style = copy(ws.cell(p["header"] + 1, p["code_col"] + 1)._style)
                    ws.column_dimensions[get_column_letter(col + n)].width = 32
                if ws.auto_filter.ref:
                    a, b, last, d = range_boundaries(ws.auto_filter.ref)
                    if last >= p["last_col"] + 1:
                        ws.auto_filter.ref = f"{get_column_letter(a)}{b}:{get_column_letter(max(last, col + len(titles) - 1))}{d}"
            for i in range(p["header"] + 1, p["last_row"] + 1):
                line = table[i]
                code = _code(line[p["code_col"]]) if p["code_col"] < len(line) else ""
                if not code:
                    continue
                text, sure = find(code, p["service"])
                c = _put(ws, i + 1 + shift, col, text)
                if not sure:
                    c.fill = warn
                if many:
                    _put(ws, i + 1 + shift, col + 1, meta["name"])
            targets[key] = (ws, p["last_row"] + 1 + shift)
    return _bytes(out)
