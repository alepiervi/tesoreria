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
    "quota_m6": ("Quota M+6 (se ha una colonna sua)", False, ["quota m+6", "quota m6", "gettone m+6", "gettone m6", "compenso m+6", "compenso m6", "m+6", "m6"]),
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
    "inserimento": ("Data di inserimento", False, ["data inserimento", "data inserito", "inserimento", "data contratto", "data vendita", "data pda",
                                                 "data ordine", "insert date", "order date"]),
    "mnp": ("Portabilità (MNP)", False, ["mnp", "portabilita", "tipo sim"]),
    "data": ("Data di attivazione", False, ["data attivazione", "activation date", "data attivo", "data"]),
}
PRODUCTION_FIELDS = {
    "struttura": DAILY_FIELDS["struttura"],
    "shp": ("SHP (numero, oppure sì/no)", False, ["shp", "numero shp", "n shp", "totale shp", "soho professional", "soho"]),
    "segmento": ("Tipo di cliente (RES, SHP…)", False, ["segmento", "tipo cliente", "tipologia cliente", "target", "mercato", "canale"]),
    "quantita": ("Numero di contratti (se ogni riga è un totale)", False, ["quantita", "numero contratti", "n contratti", "numero pda", "n pda", "pezzi",
                                                                        "produzione lorda", "lordo", "inseriti", "totale"]),
    "offerta": DAILY_FIELDS["offerta"],
    "servizio": ("Servizio (fisso, mobile, luce, gas)", False, ["tipo servizio", "settore", "tecnologia"]),
    "mese": ("Mese o data di inserimento", False, ["data inserimento", "mese inserimento", "inserimento", "data contratto", "data vendita", "data pda", "mese", "data"]),
}
FILE_FIELDS = {"master": MASTER_FIELDS, "daily": DAILY_FIELDS, "production": PRODUCTION_FIELDS}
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
    fields = FILE_FIELDS[kind]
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
        for rec in out["records"]:
            rec["_row"] = numbers[name][rec["_row"]]
        last_col = max(i for r in rows for i, c in enumerate(r) if str(c).strip())
        place = {"title": name, "service": service, "header": header, "code_col": out.pop("code_col"), "last_row": numbers[name][-1], "last_col": last_col}
        tables.append({"service": service, "place": place, **out})
    return {"tables": tables, "ignored": ignored}


def _read_table(kind: str, label: str, rows: list[list], fields: dict, mapping: dict | None, saved: dict | None, review: bool, need_month: bool) -> dict:
    known = {h for h in ((mapping or saved or {}).values()) if h}
    idx, headers, proposed = detect(rows, fields, mapping or saved)
    exact = mapping or (saved if known and known <= set(headers) else None)
    if kind == "master" and re.search(r"attivaz|competenz", norm(proposed.get("mese") or "")):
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
    code_col = {h: i for i, h in enumerate(headers)}.get(proposed.get("codice_cliente"))
    found = [{**rec, "_row": i} for i in range(idx + 1, len(rows)) for rec in records([rows[idx], rows[i]], 0, headers, proposed)]
    return {"records": found, "mapping": proposed, "header_idx": idx, "code_col": code_col}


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


M6 = re.compile(r"\bm ?\+? ?6\b|\b(6|sei) mes")


def _kind_of(text: str) -> str:
    n = norm(text)
    if M6.search(n):
        return "m6"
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


def _mnp(value, text: str) -> str | None:
    """Portabilità del numero: «si», «no» oppure None se non si capisce."""
    v = norm(value)
    if v in {"si", "s", "yes", "x", "1", "true"}:
        return "si"
    if v in {"no", "n", "0", "false"}:
        return "no"
    n = f"{v} {norm(text)}"
    if re.search(r"\b(no|non|senza) mnp\b|nuov[oa] (numer|sim|linea)", n):
        return "no"
    return "si" if re.search(r"\bmnp\b|portabil", n) else None


def _related(a: str, b: str) -> int:
    """2 = stessa offerta, 1 = una contiene l'altra, 0 = diverse o mancanti."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0
    return 2 if a == b else int(a in b or b in a)


def _units(payments: list[dict]) -> list[list[dict]]:
    """Divide i pagamenti di un codice in attivazioni: base e obiettivo della stessa offerta stanno insieme, un secondo compenso base è un'altra attivazione."""
    groups: dict[tuple, list[list[dict]]] = {}
    for p in sorted(payments, key=lambda p: p["total"] < 0):
        units = groups.setdefault((p["service"], norm(p["offer"])), [])
        if p["total"] < 0:  # uno storno segue il pagamento che annulla
            unit = next((u for u in units if any(x["total"] == -p["total"] and x["keys"] == p["keys"] for x in u)), units[0] if units else None)
        else:
            unit = next((u for u in units if not any(x["keys"] & p["keys"] for x in u if x["total"] >= 0)), None)
        if unit is None:
            units.append([p])
        else:
            unit.append(p)
    out = [u for units in groups.values() for u in units]
    has = lambda u, k: any(k in p["keys"] for p in u)  # noqa: E731
    for u in [u for u in out if all(p["keys"] == {"objective"} for p in u)]:  # obiettivo con un nome d'offerta diverso dal suo compenso base
        free = [b for b in out if b[0]["service"] == u[0]["service"] and has(b, "base") and not has(b, "objective")]
        close = [b for b in free if _related(b[0]["offer"], u[0]["offer"])] or [b for b in free if not norm(b[0]["offer"]) or not norm(u[0]["offer"])]
        target = close[0] if close else free[0] if len(free) == 1 else None
        if target is not None:
            target.extend(u)
            out.remove(u)
    return sorted(out, key=lambda u: min(p["seq"] for p in u))


def _total(unit: list[dict]) -> int:
    return sum(p["total"] for p in unit)


def _paid_summary(units: list[list[dict]], outside: dict | None = None) -> dict:
    p = {"shown": "", "name": "", "offers": [], "payments": 0, "base": 0, "objective": 0, "other": 0, "m6": 0, "paid_in": defaultdict(int),
         "outside": outside or {}, "refs": [], "units": units}
    for x in (x for u in units for x in u):
        p["shown"], p["name"] = p["shown"] or x["shown"], p["name"] or x["name"]
        p["payments"] += 1
        p["paid_in"][x["month"]] += x["total"]
        for k, v in x["amounts"].items():
            p[k] += v
        if x["offer"] and x["offer"] not in p["offers"]:
            p["offers"].append(x["offer"])
        if x["ref"]:
            p["refs"].append(x["ref"])
    return p


def _daily_summary(entries: list[dict]) -> dict:
    d = {"shown": "", "name": "", "date": None, "inserted": None, "mnp": None, "structures": {}, "offers": [], "statuses": [], "files": defaultdict(int), "entries": entries}
    for e in entries:
        d["files"][e["file"]] += 1
        for k in ("shown", "name", "date", "inserted", "mnp"):
            d[k] = d[k] or e[k]
        if norm(e["structure"]):
            d["structures"].setdefault(norm(e["structure"]), e["structure"])
        for key, value in (("offers", e["offer"]), ("statuses", e["status"])):
            if value and value not in d[key]:
                d[key].append(value)
    return d


def _by_offer(p: dict | None, d: dict | None) -> list[tuple]:
    """Stessa struttura: ogni offerta è un'attivazione, la stessa offerta conta una volta sola. [(pagamenti, daily)]"""
    if not p or not d or not p["payments"]:
        return [(p, d)]
    groups: dict[str, list] = {}
    for u in p["units"]:
        groups.setdefault(norm(next((x["offer"] for x in u if x["offer"]), "")), []).append(u)
    blank = groups.pop("", [])
    if not groups:
        paid = [u for u in blank if _total(u) > 0]
        if len(d["offers"]) > 1 and len(paid) == len(blank) == len(d["offers"]):
            return [(_paid_summary([u], p["outside"]), _daily_summary([e for e in d["entries"] if e["offer"] == o])) for u, o in zip(blank, d["offers"])]
        return [(p, d)]
    next(iter(groups.values())).extend(blank)
    matched = {}
    for offer in d["offers"]:
        best = max(groups, key=lambda g: _related(g, offer))
        if _related(best, offer):
            matched[offer] = best
    if not matched and len(groups) == 1:
        return [(p, d)]
    out = []
    for g, units in groups.items():
        mine = [e for e in d["entries"] if matched.get(e["offer"]) == g]
        # se il Daily non riporta l'offerta vale quella della Rendicontazione
        shared = _daily_summary([{**e, "offer": ""} for e in d["entries"][:1]])
        out.append((_paid_summary(units, p["outside"]), _daily_summary(mine) if mine else shared))
    if len(groups) == len({*matched.values()}):
        out += [(None, _daily_summary([e for e in d["entries"] if e["offer"] == o])) for o in d["offers"] if o not in matched]
    return out


def _by_structure(units: list[list[dict]], entries: list[dict], outside: dict) -> list[tuple]:
    """Strutture diverse: divide le attivazioni per servizio e offerta, poi per ordine. [(servizio, pagamenti, daily, servizio nel Daily, note)]"""
    slots: dict[tuple, list[dict]] = {}
    for e in entries:
        slots.setdefault((e["service"], norm(e["structure"]), norm(e["offer"])), []).append(e)
    names = ", ".join({norm(e["structure"]): e["structure"] for e in entries if norm(e["structure"])}.values())
    info = [(next((x["service"] for x in u if x["service"]), None), next((x["offer"] for x in u if x["offer"]), "")) for u in units]

    def score(n, slot):
        (service, offer), other = info[n], slot[0]
        same = 0 if not service or not other else 2 if service == other else 1 if FAMILY[service] == FAMILY[other] else -1
        return same, _related(offer, slots[slot][0]["offer"])

    given, used, waiting = {}, set(), {}
    for n in range(len(units)):
        top = max(score(n, k) for k in slots)
        best = [k for k in slots if score(n, k) == top]
        if len({k[1] for k in best}) == 1:
            given[n] = (next((k for k in best if k not in used), best[0]), False)
            used.add(given[n][0])
        else:
            waiting.setdefault(tuple(best), []).append(n)
    unclear, out = {}, []
    for best, ns in sorted(waiting.items(), key=lambda w: len(w[0])):
        free = [k for k in best if k not in used]
        left = ns
        if free and sum(_total(units[n]) > 0 for n in ns) >= len(free):
            payable = sorted(ns, key=lambda n: (_total(units[n]) <= 0, n))
            for n, k in zip(payable, free):
                given[n] = (k, True)
                used.add(k)
            left = payable[len(free):]
        for n in left:
            unclear.setdefault((info[n][0], norm(info[n][1]), free and tuple(free) or best), []).append(n)
    grouped: dict[tuple, list] = {}
    for n, (k, guessed) in sorted(given.items()):
        grouped.setdefault((k[1], info[n][0] or k[0], norm(info[n][1]) or k[2]), []).append((n, k, guessed))
    for (_, service, _), items in grouped.items():
        keys = dict.fromkeys(k for _, k, _ in items)
        other = next((SERVICES[k[0]] for k in keys if k[0] and service and k[0] != service), None)
        notes = [f"Codice con più strutture nel Daily ({names}): righe divise in base all'ordine"] if any(g for _, _, g in items) else []
        out.append((service, _paid_summary([units[n] for n, _, _ in items], outside), _daily_summary([e for k in keys for e in slots[k]]), other, notes))
    for (service, _, best), ns in unclear.items():
        used.update(best)
        out.append((service, _paid_summary([units[n] for n in ns], outside), _daily_summary([e for k in best for e in slots[k]]), None,
                    ["Servizio, offerta e numero di attivazioni pagate non bastano per capire a quale struttura spetta"]))
    out += [(k[0], None, _daily_summary(v), None, []) for k, v in slots.items() if k not in used]
    return out


def merge(masters: list[tuple], dailies: list[tuple], months: list[str]) -> tuple[list[dict], dict]:
    """Una riga per attivazione (codice cliente, servizio, struttura e offerta), con la somma dei pagamenti del periodo.

    masters: (righe, mese del file, servizio); senza mese si legge dalla colonna «mese» di ogni riga.
    dailies: (righe, numero del file, servizio)."""
    stats = {"master_rows": sum(len(m[0]) for m in masters), "daily_rows": sum(len(d[0]) for d in dailies), "master_skipped": 0,
             "daily_skipped": 0, "unreadable": [], "unreadable_months": [], "outside": 0}
    paid: dict[str, list] = defaultdict(list)
    late: dict[str, list] = defaultdict(list)  # quote M+6: non sono nuove attivazioni
    outside: dict[str, dict] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    ours: dict[str, list] = defaultdict(list)
    for rows, file_no, service in dailies:
        for r in rows:
            code = _code(r.get("codice_cliente"))
            if not code:
                stats["daily_skipped"] += 1
                continue
            ours[code].append({"service": service, "file": file_no, "shown": _text(r["codice_cliente"]), "name": _text(r.get("cliente")),
                               "date": parse_date_any(r.get("data")), "inserted": parse_date_any(r.get("inserimento")),
                               "mnp": _mnp(r.get("mnp"), _text(r.get("offerta"))), "structure": _text(r.get("struttura")), "offer": _text(r.get("offerta")),
                               "status": _text(r.get("stato"))})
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
                    keys = {k for k, v in amounts.items() if v} or {"base"}
                else:
                    kind = _kind_of(_text(r.get("tipo")))
                    amounts = {kind: _cents(r.get("importo") or 0)}
                    keys = {kind if kind != "other" else f"other {norm(r.get('tipo'))}"}
                parts = [(paid, amounts, keys)] if "m6" not in amounts else [(late, amounts, keys)]
                quota = _cents(r.get("quota_m6") or 0)
                if quota:
                    parts = [p for p in parts if sum(p[1].values())] + [(late, {"m6": quota}, {"m6"})]
            except ValueError:
                stats["unreadable"].append(shown)
                continue
            if month not in months:
                stats["outside"] += 1
                outside[code][service][month] += sum(v for where, a, _ in parts if where is paid for v in a.values())
                continue
            for where, amounts, keys in parts:
                where[code].append({"service": service, "shown": shown, "name": _text(r.get("cliente")), "offer": _text(r.get("offerta")), "month": month,
                               "amounts": amounts, "keys": keys, "total": sum(amounts.values()), "ref": r.get("_ref"), "seq": len(where[code])})
    with_services = any(t[2] for t in [*masters, *dailies])
    out = []
    for code, m6 in [*((c, False) for c in dict.fromkeys([*ours, *paid])), *((c, True) for c in late)]:
        entries, units, away = ours.get(code, []), _units((late if m6 else paid).get(code, [])), {} if m6 else outside.get(code, {})
        if len({norm(e["structure"]) for e in entries if norm(e["structure"])}) > 1:
            if with_services:
                entries = [{**e, "service": e["service"] or guess_service([e["offer"]])} for e in entries]
            total_away = defaultdict(int)
            for by_month in away.values():
                for m, v in by_month.items():
                    total_away[m] += v
            found = _by_structure(units, entries, total_away)
        else:
            services = dict.fromkeys([*(u[0]["service"] for u in units), *away])
            p_by = {s: _paid_summary([u for u in units if u[0]["service"] == s], away.get(s)) for s in services}
            d_by = {s: _daily_summary([e for e in entries if e["service"] == s]) for s in dict.fromkeys(e["service"] for e in entries)}
            if None in d_by and max(d_by[None]["files"].values()) <= len(p_by):
                d_by[None]["files"] = {0: 1}  # più servizi in un Daily senza fogli non sono un doppione
            found = [(service, p1, d1, other, []) for service, p, d, other in _join(p_by, d_by) for p1, d1 in _by_offer(p, d)]
        for service, p, d, other, notes in found:
            if not d and not p["payments"]:
                continue
            p, d = p or {}, d or {}
            if not p.get("payments") and (m6 or code in late):
                continue  # la quota M+6 dimostra che l'attivazione era già stata pagata
            offers = d.get("offers", [])
            pay_months = sorted(m for m, v in p.get("paid_in", {}).items() if v > 0)
            times = sum(_total(u) > 0 for u in p.get("units", []))
            if d and times > max(len(pay_months), 1):
                notes = [*notes, f"Pagata {times} volte per la stessa offerta: conta come una sola attivazione"]
            out.append({
                "code": code, "service": service or (guess_service(offers) if with_services else None), "daily_service": other,
                "customer_no": d.get("shown") or p["shown"], "name": d.get("name") or p.get("name", ""), "offers": offers,
                "master_offers": p.get("offers", []), "structures": list(d.get("structures", {}).values()), "statuses": d.get("statuses", []),
                "date": d.get("date"), "daily_count": max(d["files"].values()) if d else 0, "payments": p.get("payments", 0),
                "inserted": d.get("inserted"), "mnp": d.get("mnp") or _mnp("", " ".join(p.get("offers", []))), "m6": m6,
                "base": p.get("base", 0), "objective": p.get("objective", 0), "other": p.get("other", 0) + p.get("m6", 0), "notes": notes, "master_refs": p.get("refs", []),
                "pay_months": pay_months, "outside_months": sorted(m for m, v in p.get("outside", {}).items() if v > 0)})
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


STOP = {"fastweb", "fw", "con", "e", "offerta"}


def _tokens(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", norm(text)))
    return words - STOP or words


def _match(name: str, offers: list[str]) -> int | None:
    """Quanto è preciso il nome dell'offerta (0 = vale per tutte), None se non corrisponde."""
    words = _tokens(name)
    if not words:
        return 0
    return sum(map(len, words)) if any(words <= _tokens(o) or norm(name) in norm(o) for o in offers) else None


def _excluded(t: dict, offers: list[str]) -> bool:
    return any(norm(w) in norm(o) for w in t.get("exclude") or [] if norm(w) for o in offers)


def _pick(tariffs: list[dict], service: str | None, offers: list[str], mnp: str | None = None) -> tuple[dict | None, int | None, str | None]:
    """(tabella, riga, problema). Vince l'offerta più precisa, poi il servizio e la portabilità; una riga senza offerta vale per tutte."""
    fits = [t for t in tariffs if not t.get("services") or not service or service in t["services"]]
    if not fits:
        return None, None, "nessuna"
    live = [t for t in fits if not _excluded(t, offers)]
    if not live:
        return None, None, "esclusa"
    scored = []
    for t in live:
        for i, r in enumerate(t["rows"]):
            m, rs, rm = _match(r.get("offer"), offers), r.get("service"), r.get("mnp")
            if m is not None and (not rs or not service or rs == service) and (not rm or not mnp or rm == mnp):
                scored.append(((m, bool(rs and service), bool(rm and mnp), bool(t.get("services") and service)), t, i))
    if not scored:
        return (live[0] if len(live) == 1 else None), None, "offerta"
    top = max(s[0] for s in scored)
    best = [s for s in scored if s[0] == top]
    if any(s[1] is not best[0][1] for s in best):
        return None, None, "dubbio"
    if not mnp and len({best[0][1]["rows"][s[2]].get("mnp") for s in best}) > 1:
        return best[0][1], None, "mnp"
    return best[0][1], best[0][2], None


def _count_key(t: dict, row: int | None, service: str | None) -> tuple | None:
    """Quali contratti si sommano per la soglia: SHP, tutta la gara, il servizio o la singola riga."""
    by = "shp" if t.get("count_what") == "shp" else t.get("count_by") or ("row" if t.get("per_offer") else "total")
    if by == "shp":
        return t.get("id"), by, None, "SHP"
    if by == "service":
        return t.get("id"), by, service, SERVICES.get(service, "")
    if by == "row":
        if row is None:
            return None
        r = t["rows"][row]
        return t.get("id"), by, row, r.get("offer") or SERVICES.get(r.get("service"), "") or services_label(t.get("services"))
    return t.get("id"), by, None, services_label(t.get("services"))


# ------------------------------------------------------------------ produzione lorda

SHP = re.compile(r"\b(shp|soho|professional|business|b2b|partita iva|p iva|piva)\b")


def read_production(tables: list[tuple], months: list[str]) -> tuple[list[dict], int]:
    """Contratti inseriti per struttura: una riga per contratto oppure totali. tables: (righe, mese scelto, servizio). Restituisce anche le righe senza mese."""
    out, no_month = defaultdict(int), 0
    for rows, fixed, service in tables:
        for r in rows:
            name = _text(r.get("struttura"))
            if not norm(name) or norm(name).startswith("total"):
                continue
            month = fixed or parse_month(r.get("mese"), months)
            if not month:
                no_month += 1
                continue
            offer = _text(r.get("offerta"))
            kind = service or guess_service([_text(r.get("servizio"))]) or guess_service([offer])

            def number(v):
                try:
                    return round(_cents(v) / 100) if v not in (None, "") else None
                except ValueError:
                    return None
            total, shp = number(r.get("quantita")), number(r.get("shp"))
            flag = norm(r.get("shp")) in {"si", "s", "x", "yes", "shp"} or bool(SHP.search(f"{norm(r.get('segmento'))} {norm(offer)}"))
            if shp is not None and (total is not None or not offer):  # riga di totali con una colonna SHP
                out[(norm(name), month, kind, offer, True)] += shp
                out[(norm(name), month, kind, offer, False)] += max((total or shp) - shp, 0)
            else:
                out[(norm(name), month, kind, offer, flag or shp == 1)] += 1 if total is None else total
    keys = ("structure", "month", "service", "offer", "shp")
    return [{**dict(zip(keys, k)), "qty": n} for k, n in out.items()], no_month


def _produced(production: list[dict], members: set[str], month: str, t: dict, key: tuple) -> int:
    total = 0
    for x in production:
        if x["month"] != month or x["structure"] not in members or _excluded(t, [x["offer"]]):
            continue
        if key[1] == "shp":
            ok = x["shp"]
        elif key[1] == "service":
            ok = x["service"] == key[2]
        elif key[1] == "row":
            ok = _match(t["rows"][key[2]].get("offer"), [x["offer"]]) is not None
        else:
            ok = not t.get("services") or x["service"] in t["services"] or (not x["service"] and not x["offer"])
        total += x["qty"] if ok else 0
    return total


def sale_month(x: dict) -> str | None:
    """Mese di inserimento del contratto; se manca, quello di attivazione."""
    return (x.get("inserted") or x["date"] or "")[:7] or None


def _tier(row: dict, count: int) -> dict | None:
    reached = [t for t in row["tiers"] if count >= t["min"]]
    return max(reached, key=lambda t: t["min"]) if reached else None


PROBLEMS = {"nessuna": "nessuna valida per {who}", "offerta": "offerta non trovata", "dubbio": "più di una possibile, servizio o offerta non chiari",
            "mnp": "non si capisce se è con portabilità (MNP)", "esclusa": "offerta esclusa dalla gara"}


def compute(raw: list[dict], months: list[str], tariffs: dict[str, dict], groups: list[dict], production: list[dict] | None = None) -> dict:
    """tariffs: {mese: {gare: [...], tables: [...], base: tabella dei compensi base}}.

    Le soglie del committente contano i contratti validi del Daily nel mese di inserimento. Quelle delle strutture contano la
    Produzione lorda; senza quel file contano le attivazioni pagate, nel mese del pagamento."""
    any_gara = any(t["gare"] for t in tariffs.values())
    any_table = any(t["tables"] for t in tariffs.values())
    any_base = any(t.get("base") for t in tariffs.values())
    group_of = {norm(m): g["name"] for g in groups for m in g["members"]}
    members = defaultdict(set)
    for m, g in group_of.items():
        members[norm(g)].add(m)
    none = {"gare": [], "tables": []}
    rows, gara_count, unit_count, unit_total = [], defaultdict(int), defaultdict(int), defaultdict(int)
    for x in raw:
        r = {**x, "issues": list(x.get("notes") or []), "service": x.get("service"), "m6": bool(x.get("m6"))}
        offers = x["offers"] or x["master_offers"]
        r["offer"] = ", ".join(offers)
        r["paid_cents"] = x["base"] + x["objective"] + x["other"]
        r["structure"] = x["structures"][0] if len(x["structures"]) == 1 else None
        states = {guess_status(s) for s in x["statuses"]}
        inactive = bool(states) and states <= {"ko", "cessata", "in_lavorazione"}
        if r["m6"]:
            r["status"] = "m6"
        elif r["paid_cents"] > 0:
            r["status"] = "pagata" if x["daily_count"] else "solo_master"
        elif not x["daily_count"]:
            r["status"] = "solo_master"
        else:
            r["status"] = "non_attesa" if inactive and not x["payments"] else "non_pagata"
        if len(x["structures"]) > 1:
            r["issues"].append("Nel Daily compare con più strutture: " + ", ".join(x["structures"]))
        elif x["daily_count"] and not x["structures"]:
            r["issues"].append("Nel Daily manca la struttura")
        elif r["m6"] and not x["daily_count"]:
            r["issues"].append("Quota M+6: il contratto non è nel Daily caricato, aggiungi il Daily del mese di inserimento")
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
        r["sale_month"] = sale_month(x) or r["month"]
        r["_tm"] = r["sale_month"] if production is not None or r["m6"] else r["month"]
        gare, tables = tariffs.get(r["sale_month"], none), tariffs.get(r["_tm"], none)
        if r["m6"]:
            gare, tables = gare if gare["gare"] else tariffs[r["month"]], tables if tables["tables"] else tariffs[r["month"]]
        args = r["service"], offers, x.get("mnp")
        r["_gara"], r["_table"] = _pick(gare["gare"], *args), _pick(tables["tables"], *args)
        r["_base"] = _pick([gare["base"]], *args) if gare.get("base") else None
        r["_gkey"], r["_tkey"] = (_count_key(t[0], t[1], r["service"]) if t[0] else None for t in (r["_gara"], r["_table"]))
        r["gara"] = r["_gara"][0]["name"] if r["_gara"][0] else None
        r["_unit"] = norm(group_of.get(norm(r["structure"])) or r["structure"]) if r["structure"] else None
        if x["daily_count"] and not r["m6"] and not inactive:
            gara_count[(r["sale_month"], r["_gkey"])] += 1
        if r["status"] == "pagata" and r["_unit"]:
            unit_count[(r["_unit"], r["_tm"], r["_tkey"])] += 1
            unit_total[r["_unit"]] += 1
        rows.append(r)

    produced, seen_production = {}, set()
    if production is not None:
        by_id = {t["id"]: t for s in tariffs.values() for t in s["tables"] if t.get("id")}
        seen_production = {(x["structure"], x["month"]) for x in production}
        for unit, m, key in unit_count:
            if key:
                produced[(unit, m, key)] = _produced(production, members[unit] or {unit}, m, by_id[key[0]], key)
        for unit in unit_total:
            unit_total[unit] = sum(x["qty"] for x in production if x["structure"] in (members[unit] or {unit}))

    structures: dict[str, dict] = {}
    for r in rows:
        r["expected_base"] = r["expected_objective"] = r["expected_cents"] = r["diff_cents"] = r["payout_cents"] = None
        mm = r["sale_month"]
        who = " ".join(filter(None, [SERVICES.get(r["service"]), month_label(mm)]))
        gara, row, problem = r["_gara"]
        if any_gara and problem and problem != "esclusa" and (r["status"] in {"pagata", "m6"} or (r["status"] == "non_pagata" and problem != "nessuna")):
            r["issues"].append(f"Importo di gara non controllato: {PROBLEMS[problem].format(who=who)}")
        g = gara["rows"][row] if row is not None else None
        if r["m6"]:
            if g and g.get("m6_cents"):
                r["expected_cents"] = g["m6_cents"]
                r["diff_cents"] = r["paid_cents"] - r["expected_cents"]
                if r["diff_cents"]:
                    r["issues"].append("Quota M+6 diversa dalla gara")
        elif r["status"] in {"pagata", "non_pagata"}:
            if g:
                tier = _tier(g, gara_count[(mm, r["_gkey"])])
                r["expected_objective"] = tier["amount_cents"] if tier else 0
                if not r["_base"] and any(x.get("base_cents") for x in gara["rows"]):
                    r["expected_base"] = g["base_cents"]
            elif problem == "esclusa":
                r["expected_objective"] = 0
            if r["_base"]:
                t, i, why = r["_base"]
                if i is not None:
                    r["expected_base"] = t["rows"][i]["base_cents"]
                else:
                    r["issues"].append(f"Compenso base non controllato: {PROBLEMS[why].format(who=who)}")
            known = [k for k in ("base", "objective") if r[f"expected_{k}"] is not None]
            if known and (len(known) == 2 or not r["other"]):
                r["expected_cents"] = sum(r[f"expected_{k}"] for k in known)
                r["diff_cents"] = (r["paid_cents"] if len(known) == 2 else r[known[0]]) - r["expected_cents"]
                if r["status"] == "pagata" and r["other"]:
                    if r["diff_cents"]:
                        r["issues"].append("Totale pagato diverso da compenso base e gare")
                elif r["status"] == "pagata":
                    r["issues"] += [text for k, text in (("base", "Compenso base diverso dal previsto"), ("objective", "Compenso ad obiettivo diverso dalle gare"))
                                    if k in known and r[k] != r[f"expected_{k}"]]
        r["different"] = r["status"] in {"pagata", "m6"} and r["diff_cents"] is not None and bool(
            r["diff_cents"] or (not r["other"] and r["expected_base"] is not None and r["base"] != r["expected_base"]))
        if not r["structure"]:
            continue
        s = structures.setdefault(norm(r["structure"]), {
            "key": norm(r["structure"]), "name": r["structure"], "group": group_of.get(norm(r["structure"])), "paid": 0, "unpaid": 0, "m6": 0,
            "different": 0, "payout_cents": 0 if any_table else None, "without_amount": 0, "production": unit_total[r["_unit"]],
            "parts": [{"month": m, "label": k[3] if k else "", "paid": 0, "production": produced.get((u, m, k), n), "payout_cents": 0 if k else None, "_key": k}
                      for (u, m, k), n in sorted(unit_count.items(), key=lambda c: (c[0][1], str(c[0][2]))) if u == r["_unit"]]})
        s["paid"] += r["status"] == "pagata"
        s["unpaid"] += r["status"] == "non_pagata"
        s["m6"] += r["m6"] and r["paid_cents"] > 0
        s["different"] += r["different"]
        if not (r["status"] == "pagata" or (r["m6"] and r["paid_cents"] > 0)):
            continue
        part = None
        if not r["m6"]:
            part = next(p for p in s["parts"] if p["month"] == r["_tm"] and p["_key"] == r["_tkey"])
            part["paid"] += 1
        if not any_table:
            continue
        table, row, problem = r["_table"]
        t = table["rows"][row] if row is not None else None
        amount = why = None
        if problem:
            why = PROBLEMS[problem].format(who=" ".join(filter(None, [SERVICES.get(r["service"]), month_label(r["_tm"])])))
        elif r["m6"]:
            amount, why = t.get("m6_cents") or None, "quota M+6 non prevista"
        elif max((x["min"] for x in t["tiers"]), default=0) == 0:
            tier = _tier(t, 0)
            amount, why = tier and tier["amount_cents"], "importo mancante"
        elif production is None and r["_tkey"][1] == "shp":
            why = "manca la Produzione lorda con gli SHP inseriti"
        elif production is not None and not any((m, r["_tm"]) in seen_production for m in members[r["_unit"]] or {r["_unit"]}):
            why = f"struttura non trovata nella Produzione lorda di {month_label(r['_tm'])}"
        else:
            tier = _tier(t, part["production"])
            if tier:
                amount, r["tier_min"] = tier["amount_cents"], tier["min"]
            else:
                why = "soglia minima della struttura non raggiunta"
        if amount is None:
            s["without_amount"] += 1
            r["issues"].append(f"Compenso della struttura non calcolato: {why}")
            continue
        r["payout_cents"] = amount
        s["payout_cents"] += amount
        if part:
            part["payout_cents"] += amount
    for r in rows:
        for k in ("_gara", "_table", "_gkey", "_tkey", "_unit", "_tm", "_base"):
            r.pop(k)
    for s in structures.values():
        for p in s["parts"]:
            p.pop("_key")

    count = lambda st: sum(r["status"] == st for r in rows)  # noqa: E731
    checked = [r for r in rows if r["diff_cents"] is not None]
    summary = {
        "paid": count("pagata"), "unpaid": count("non_pagata"), "not_expected": count("non_attesa"), "only_master": count("solo_master"), "m6": count("m6"),
        "different": sum(r["different"] for r in rows), "to_verify": sum(bool(r["issues"]) for r in rows),
        "no_structure": sum(r["status"] == "pagata" and not r["structure"] for r in rows),
        "no_sale_date": sum(bool(r["daily_count"]) and not r.get("inserted") for r in rows),
        "production": sum(r["paid_cents"] > 0 and not r["m6"] for r in rows),
        "paid_cents": sum(r["paid_cents"] for r in rows),
        "diff_cents": sum(r["diff_cents"] for r in checked if r["status"] in {"pagata", "m6"}),
        "missing_cents": -sum(r["diff_cents"] for r in checked if r["status"] == "non_pagata"),
        "payout_cents": sum(s["payout_cents"] or 0 for s in structures.values()) if any_table else None}
    return {"rows": rows, "structures": sorted(structures.values(), key=lambda s: s["name"].lower()), "summary": summary, "has_base": any_base}


# ------------------------------------------------------------------ gare dal PDF

GARE_PROMPT = (
    "Questo PDF è una lettera di gara con gli incentivi per contratti di telefonia ed energia. Trascrivi TUTTE le tabelle con importi in euro per offerta. "
    "Rispondi SOLO con un JSON compatto, senza spazi superflui: "
    '{"dal": "AAAA-MM" o null, "al": "AAAA-MM" o null, "tabelle": [{"nome": "committente, segmento e servizio, per esempio Fastweb B2C Fisso", '
    '"servizi": ["F", "M", "L", "G"], "conta": "contratti|shp", "soglie": [interi], "righe": [{"offerta": "nome", "servizio": "F|M|L|G", '
    '"mnp": "si|no" o null, "importi": [un numero o null per ogni soglia], "m6": numero o null}], "escluse": ["parole"], "note": "testo breve"}]}. '
    "Servizi: F = fisso (wireline, casa, FWA), M = mobile (SIM, USIM), L = luce (energy), G = gas. "
    "Una voce di tabelle per ogni tabella del documento: residenziale, liste hot/lead, soho professional (SHP), small, mobile, luce, gas. Se Luce e Gas hanno le "
    "soglie in una sola tabella, resta una tabella con servizi L e G. "
    "soglie: il numero di contratti da raggiungere, in ordine crescente. «50» resta 50; «> 2» diventa 3, perché serve superare 2. Il numero d'ordine della soglia "
    "(1, 2, 3...) non è la soglia. Se la tabella dà solo un importo per offerta, senza soglie, usa soglie [0]. "
    "conta: shp se le righe di soglia sono etichettate SHP e le colonne sono offerte (conta il numero di contratti SHP), altrimenti contratti. "
    "offerta: il nome come scritto, senza la parola del servizio aggiunta da te. Se la colonna degli importi non è un'offerta (per esempio «Gettone PDA») usa come offerta il segmento della tabella, per esempio Small. Se una colonna vale per due nomi (CASA/CASA PRO) fai una riga per ciascun nome. "
    "Per le liste hot/lead aggiungi «Liste Hot» al nome dell'offerta. mnp: solo se la tabella distingue MNP e NO MNP (o dice solo MNP). "
    "m6: la quota M+6 o M6, riportata su ogni riga a cui si applica. "
    "escluse: parole che identificano offerte fuori gara, per esempio Placet, Vulnerabil. Non creare righe per colonne «non in gara», gettoni aggiuntivi, coupon o importi zero. "
    "note: in poche parole bonus, malus, gettoni extra, decommissioning, riduzioni e condizioni che riguardano quella tabella. "
    "Riporta solo valori scritti nel documento, leggendo con attenzione anche le tabelle che sono immagini: non inventare e non calcolare. "
    "Se il periodo non è scritto nel testo, usa il mese nel nome del file: ")


def drafts_from_ai(data: dict) -> list[dict]:
    def money(v):
        try:
            return max(_cents(v), 0) if v not in (None, "") else None
        except ValueError:
            return None

    def month(v):
        return v if isinstance(v, str) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", v) else None

    start = month(data.get("dal")) or month(data.get("al"))
    end = max(start, month(data.get("al")) or start) if start else None
    out = []
    for g in data.get("tabelle") or []:
        services = [s for s in SERVICES if s in (g.get("servizi") or [])]
        mins = [int(m) if str(m).isdigit() else None for m in g.get("soglie") or []]
        rows, bad = [], False
        for r in g.get("righe") or []:
            amounts = [money(v) for v in r.get("importi") or []]
            bad = bad or len(amounts) != len(mins)
            tiers = {m: a for m, a in zip(mins, amounts) if m is not None and a is not None}
            if tiers or money(r.get("m6")):
                rows.append({"offer": _text(r.get("offerta")), "service": r.get("servizio") if r.get("servizio") in (services or SERVICES) else None,
                             "mnp": r.get("mnp") if r.get("mnp") in {"si", "no"} else None, "base_cents": 0, "m6_cents": money(r.get("m6")) or 0,
                             "tiers": [{"min": m, "amount_cents": a} for m, a in sorted(tiers.items())]})
        if rows:
            note = _text(g.get("note"))
            out.append({"name": _text(g.get("nome")) or "Gara", "valid_from": start, "valid_to": end, "services": services, "count_by": "total",
                        "count_what": "shp" if g.get("conta") == "shp" else "own", "exclude": [_text(w) for w in g.get("escluse") or [] if _text(w)],
                        "rows": rows, "note": f"ATTENZIONE: alcune celle non sono state lette, confronta la tabella. {note}" if bad else note})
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
    late = any(r["status"] == "m6" for r in rows)
    who = f"Produzione del gruppo {s['group']}" if s.get("group") else "Produzione"
    if multi or s.get("group") or len(s["parts"]) > 1 or check.get("production_file"):
        intro += [[" - ".join(filter(None, [who, p["label"], month_label(p["month"]) if multi else ""])), p["production"]] for p in s["parts"]]
    services = any(r.get("service") for r in rows)
    header = ["Customer no", "Cliente"] + (["Voce"] if late else []) + (["Servizio"] if services else []) + ["Offerta", "Data attivazione"] + (["Mese di pagamento"] if multi else []) + (["Soglia raggiunta", "Compenso €"] if with_amount else [])
    body = [[r["customer_no"], r["name"]] + (["Quota M+6" if r["status"] == "m6" else "Attivazione"] if late else []) + ([SERVICES.get(r.get("service"), "")] if services else []) + [r["offer"], _day(r["date"])]
            + ([month_label(r["pay_month"])] if multi else [])
            + ([f"da {r['tier_min']}" if r.get("tier_min") else "" if r["payout_cents"] is not None else "non calcolata", _eur(r["payout_cents"] or 0)] if with_amount else [])
            for r in rows if r["status"] == "pagata" or (r["status"] == "m6" and r["paid_cents"] > 0)]
    if with_amount:
        body.append(["Totale", *[""] * (len(header) - 2), _eur(s["payout_cents"])])
    ws = _sheet(wb, "Attivazioni pagate", header, body, [34, 34, 34, 24, 20, 18, 18, 14, 14], [*intro, []])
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
            if not (s["paid"] or s.get("m6")):
                continue
            name = slug(s["name"])
            while name in used:
                name += "_2"
            used.add(name)
            z.writestr(f"{name}_{period_key(check)}.xlsx", structure_xlsx(check, s, by[s["key"]]))
    return buf.getvalue()


STATUS_LABELS = {"pagata": "Pagata", "non_pagata": "Non pagata", "non_attesa": "Non attiva nel Daily", "solo_master": "Solo nella Rendicontazione", "m6": "Quota M+6"}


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
    if len(check["months"]) > 1 or check.get("production_file") or any(len(s["parts"]) > 1 for s in check["structures"]):
        _sheet(wb, "Soglie delle strutture", ["Struttura", "Gruppo", "Mese di pagamento", "Soglia per", "Pagate", "Produzione per la soglia", "Compenso €"],
               [[s["name"], s["group"] or "", month_label(p["month"]), p["label"], p["paid"], p["production"], _eur(p["payout_cents"])]
                for s in check["structures"] for p in s["parts"]], [30, 24, 20, 24, 10, 24, 14])
    return _bytes(wb)


# ------------------------------------------------------------------ Rendicontazione con la colonna Struttura

NOT_FOUND = "Non trovata nel Daily"


def master_ref(file_no: int, sheet: str, row: int) -> str:
    return f"{file_no}/{sheet}/{row}"


def _structure_finder(check: dict, rows: list[dict]):
    names = {s["key"]: s["name"] for s in check["structures"]}
    by_code, by_ref = defaultdict(list), {ref: r for r in rows for ref in r.get("master_refs") or []}
    for r in rows:
        if r["daily_count"]:
            by_code[r["code"]].append(r)

    def find(code: str, service: str | None, ref: str) -> tuple[str, bool]:
        """(testo della cella, abbinamento certo)"""
        found = by_code.get(code, [])
        same = [r for r in found if (r.get("service") == service if service else r["payments"])] or found
        if ref in by_ref:
            same = [by_ref[ref]] if by_ref[ref]["daily_count"] else []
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
    for number, (meta, data) in enumerate(files):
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
                text, sure = find(code, p["service"], master_ref(number, p["title"], i))
                c = _put(ws, i + 1 + shift, col, text)
                if not sure:
                    c.fill = warn
                if many:
                    _put(ws, i + 1 + shift, col + 1, meta["name"])
            targets[key] = (ws, p["last_row"] + 1 + shift)
    return _bytes(out)
