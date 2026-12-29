"""Controllo incrociato: Rendicontazione del committente (master) contro il nostro Daily, per codice cliente."""
import io
import re
import zipfile
from collections import defaultdict

from ..utils import to_cents
from .commissions import CommissionError, _header_score, _text, detect, guess_status, norm, norm_code, records
from .statements import StatementError, _table_from_csv, _table_from_html, _table_from_xls, detect_format, parse_date_any

MAX_ROWS = 50_000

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
AMOUNT_FIELDS = ("importo", "compenso_base", "compenso_obiettivo")


# ------------------------------------------------------------------ lettura dei file

def _sheets(filename: str, data: bytes) -> list[list[list]]:
    try:
        fmt = detect_format(filename, data)
        if fmt == "xlsx":
            from openpyxl import load_workbook
            try:
                wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            except Exception:
                raise CommissionError(f"{filename}: il file Excel non si apre.")
            return [[list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets]
        if fmt == "xls":
            return [_table_from_xls(data)]
        if fmt == "html":
            return [_table_from_html(data)]
        if fmt == "csv":
            return [_table_from_csv(data)]
    except StatementError as e:
        raise CommissionError(str(e))
    raise CommissionError(f"{filename}: serve un file Excel o CSV.")


def read_file(kind: str, filename: str, data: bytes, mapping: dict | None, saved: dict | None, review: bool = False) -> dict:
    """Restituisce {records, mapping} oppure la richiesta di indicare le colonne."""
    fields = MASTER_FIELDS if kind == "master" else DAILY_FIELDS
    tables = [[["" if c is None else c for c in r] for r in t if any(str(c if c is not None else "").strip() for c in r)]
              for t in _sheets(filename, data)]
    tables = [t for t in tables if len(t) > 1]
    if not tables:
        raise CommissionError(f"{filename}: il file è vuoto o ha solo l'intestazione.")
    known = {h for h in ((mapping or saved or {}).values()) if h}
    rows = max(tables, key=lambda t: max(_header_score(r, fields) + 3 * len(known & {str(c).strip() for c in r}) for r in t[:15]))
    if len(rows) > MAX_ROWS:
        raise CommissionError(f"{filename}: troppe righe (massimo 50.000).")
    idx, headers, proposed = detect(rows, fields, mapping or saved)
    exact = mapping or (saved if known and known <= set(headers) else None)
    if exact:
        proposed = {k: exact.get(k) if exact.get(k) in headers else None for k in fields}
    missing = [label for k, (label, req, _) in fields.items() if req and not proposed.get(k)]
    if kind == "master" and not any(proposed.get(k) for k in AMOUNT_FIELDS):
        missing.append("Importo")
        if mapping:
            raise CommissionError("Rendicontazione: indica almeno una colonna con gli importi (Importo, Compenso base o Compenso ad obiettivo).")
    if missing or (review and not mapping):
        return {"needs_mapping": True, "which": kind, "headers": headers, "mapping": proposed, "missing": missing,
                "sample": [[_text(c) for c in r] for r in rows[idx + 1: idx + 6]], "fields": {k: v[0] for k, v in fields.items()},
                "required": [k for k, v in fields.items() if v[1]]}
    return {"records": records(rows, idx, headers, proposed), "mapping": proposed}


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


def merge(master: list[dict], daily: list[dict]) -> tuple[list[dict], dict]:
    """Una riga per codice cliente, con la somma di tutti i pagamenti del master."""
    out: dict[str, dict] = {}
    stats = {"master_rows": len(master), "daily_rows": len(daily), "master_skipped": 0, "daily_skipped": 0, "unreadable": []}

    def row(code, shown):
        return out.setdefault(code, {
            "code": code, "customer_no": _text(shown), "name": "", "offers": [], "master_offers": [], "structures": {}, "statuses": [],
            "date": None, "daily_count": 0, "payments": 0, "base": 0, "objective": 0, "other": 0})

    for r in daily:
        code = _code(r.get("codice_cliente"))
        if not code:
            stats["daily_skipped"] += 1
            continue
        x = row(code, r["codice_cliente"])
        x["daily_count"] += 1
        x["name"] = x["name"] or _text(r.get("cliente"))
        x["date"] = x["date"] or parse_date_any(r.get("data"))
        name, offer, status = _text(r.get("struttura")), _text(r.get("offerta")), _text(r.get("stato"))
        if norm(name):
            x["structures"].setdefault(norm(name), name)
        if offer and offer not in x["offers"]:
            x["offers"].append(offer)
        if status and status not in x["statuses"]:
            x["statuses"].append(status)
    for r in master:
        code = _code(r.get("codice_cliente"))
        if not code:
            stats["master_skipped"] += 1
            continue
        x = row(code, r["codice_cliente"])
        x["name"] = x["name"] or _text(r.get("cliente"))
        x["payments"] += 1
        offer = _text(r.get("offerta"))
        if offer and offer not in x["master_offers"]:
            x["master_offers"].append(offer)
        try:
            split = r.get("compenso_base") not in (None, "") or r.get("compenso_obiettivo") not in (None, "")
            if split:
                x["base"] += _cents(r.get("compenso_base") or 0)
                x["objective"] += _cents(r.get("compenso_obiettivo") or 0)
            else:
                x[_kind_of(_text(r.get("tipo")))] += _cents(r.get("importo") or 0)
        except ValueError:
            stats["unreadable"].append(x["customer_no"])
    rows = list(out.values())
    for x in rows:
        x["structures"] = list(x["structures"].values())
    return rows, stats


# ------------------------------------------------------------------ calcolo

def _tariff_row(tariff: dict, offers: list[str]) -> int | None:
    """Riga della tabella per l'offerta: vince il testo più lungo, la riga senza offerta vale per tutte."""
    best, size = None, -1
    for i, r in enumerate(tariff["rows"]):
        m = norm(r.get("offer"))
        if (not m or any(m in norm(o) for o in offers)) and len(m) > size:
            best, size = i, len(m)
    return best


def _tier(row: dict, count: int) -> dict | None:
    reached = [t for t in row["tiers"] if count >= t["min"]]
    return max(reached, key=lambda t: t["min"]) if reached else None


def compute(raw: list[dict], gara: dict | None, table: dict | None, groups: list[dict]) -> dict:
    group_of = {norm(m): g["name"] for g in groups for m in g["members"]}
    rows, gara_count, unit_count = [], defaultdict(int), defaultdict(int)
    for x in raw:
        r = {**x, "issues": []}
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
        if r["status"] == "pagata" and inactive:
            r["issues"].append(f"Pagata, ma nel Daily risulta «{', '.join(x['statuses'])}»")
        if x["payments"] and r["paid_cents"] <= 0:
            r["issues"].append("È nella Rendicontazione ma con importo zero o negativo")
        r["_gara"] = _tariff_row(gara, offers) if gara else None
        r["_table"] = _tariff_row(table, offers) if table else None
        r["_unit"] = group_of.get(norm(r["structure"])) or r["structure"] if r["structure"] else None
        if r["paid_cents"] > 0:
            for k in {"*", r["_gara"]}:
                gara_count[k] += 1
            if r["status"] == "pagata" and r["_unit"]:
                for k in {"*", r["_table"]}:
                    unit_count[(norm(r["_unit"]), k)] += 1
        rows.append(r)

    structures: dict[str, dict] = {}
    for r in rows:
        r["expected_base"] = r["expected_objective"] = r["expected_cents"] = r["diff_cents"] = r["payout_cents"] = None
        if gara and r["status"] in {"pagata", "non_pagata"}:
            if r["_gara"] is None:
                r["issues"].append("Offerta non trovata nelle gare: importo non controllato")
            else:
                g = gara["rows"][r["_gara"]]
                tier = _tier(g, gara_count[r["_gara"] if gara.get("per_offer") else "*"])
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
                "different": 0, "payout_cents": 0 if table else None, "without_amount": 0,
                "production": unit_count[(norm(r["_unit"]), "*")]})
            s["paid"] += r["status"] == "pagata"
            s["unpaid"] += r["status"] == "non_pagata"
            s["different"] += r["different"]
            if table and r["status"] == "pagata":
                t = table["rows"][r["_table"]] if r["_table"] is not None else None
                tier = _tier(t, unit_count[(norm(r["_unit"]), r["_table"] if table.get("per_offer") else "*")]) if t else None
                if tier:
                    r["payout_cents"] = tier["amount_cents"]
                    r["tier_min"] = tier["min"]
                    s["payout_cents"] += tier["amount_cents"]
                else:
                    s["without_amount"] += 1
                    r["issues"].append("Soglia minima della struttura non raggiunta" if t else "Offerta non trovata nella tabella delle strutture")
        for k in ("_gara", "_table", "_unit"):
            r.pop(k)

    count = lambda st: sum(r["status"] == st for r in rows)  # noqa: E731
    checked = [r for r in rows if r["diff_cents"] is not None]
    summary = {
        "paid": count("pagata"), "unpaid": count("non_pagata"), "not_expected": count("non_attesa"), "only_master": count("solo_master"),
        "different": sum(r["different"] for r in rows), "to_verify": sum(bool(r["issues"]) for r in rows),
        "no_structure": sum(r["status"] == "pagata" and not r["structure"] for r in rows),
        "production": gara_count["*"],
        "paid_cents": sum(r["paid_cents"] for r in rows),
        "diff_cents": sum(r["diff_cents"] for r in checked if r["status"] == "pagata"),
        "missing_cents": -sum(r["diff_cents"] for r in checked if r["status"] == "non_pagata"),
        "payout_cents": sum(s["payout_cents"] or 0 for s in structures.values()) if table else None}
    return {"rows": rows, "structures": sorted(structures.values(), key=lambda s: s["name"].lower()), "summary": summary}


# ------------------------------------------------------------------ gare dal PDF

GARE_PROMPT = (
    "Questo PDF contiene le gare o gli incentivi che un committente riconosce per le attivazioni. Rispondi SOLO con un JSON: "
    '{"nome": "titolo breve", "dal": "AAAA-MM" o null, "al": "AAAA-MM" o null, "soglie_per_offerta": true|false, '
    '"righe": [{"offerta": "nome offerta, vuoto se vale per tutte", "base": numero, "soglie": [{"da": intero, "importo": numero}]}], '
    '"note": "regole che non rientrano nello schema"}. '
    "base = compenso base in euro per ogni attivazione. importo = SOLO il compenso ad obiettivo (l'extra) in euro per ogni attivazione dalla "
    "soglia in su, ESCLUSO il base: se è scritto '+10 euro' riporta 10, non sommare mai il base. Riporta tutte le soglie di tutte le offerte. "
    "Se il documento dà solo un totale che comprende il base, riporta quel totale come importo con base 0 e scrivilo nelle note. "
    "soglie_per_offerta è true se le attivazioni si contano separatamente per offerta. "
    "Riporta solo valori scritti nel documento, non inventare e non calcolare. Premi fissi, percentuali, penali e altre condizioni vanno nelle note.")


def draft_from_ai(data: dict) -> dict:
    def money(v):
        try:
            return max(_cents(v or 0), 0)
        except ValueError:
            return 0

    def month(v):
        return v if isinstance(v, str) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", v) else None

    rows = []
    for r in data.get("righe") or []:
        tiers = [{"min": int(t["da"]), "amount_cents": money(t.get("importo"))} for t in r.get("soglie") or []
                 if str(t.get("da") or "").isdigit() and int(t["da"]) > 0]
        rows.append({"offer": _text(r.get("offerta")), "base_cents": money(r.get("base")), "tiers": sorted(tiers, key=lambda t: t["min"])})
    return {"name": _text(data.get("nome")), "valid_from": month(data.get("dal")), "valid_to": month(data.get("al")),
            "per_offer": data.get("soglie_per_offerta") is True, "rows": rows, "note": _text(data.get("note"))}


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
    intro = [["Struttura", s["name"]], ["Mese", f"{check['month'][5:]}/{check['month'][:4]}"], ["Attivazioni pagate", s["paid"]]]
    if s.get("group"):
        intro.append([f"Produzione del gruppo {s['group']}", s["production"]])
    header = ["Customer no", "Cliente", "Offerta", "Data attivazione"] + (["Soglia raggiunta", "Compenso €"] if with_amount else [])
    body = [[r["customer_no"], r["name"], r["offer"], _day(r["date"])]
            + ([f"da {r['tier_min']}" if r.get("tier_min") else "non raggiunta", _eur(r["payout_cents"] or 0)] if with_amount else [])
            for r in rows if r["status"] == "pagata"]
    if with_amount:
        body.append(["Totale", "", "", "", "", _eur(s["payout_cents"])])
    ws = _sheet(wb, "Attivazioni pagate", header, body, [24, 34, 34, 18, 18, 14], [*intro, []])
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
            z.writestr(f"{name}_{check['month']}.xlsx", structure_xlsx(check, s, by[s["key"]]))
    return buf.getvalue()


STATUS_LABELS = {"pagata": "Pagata", "non_pagata": "Non pagata", "non_attesa": "Non attiva nel Daily", "solo_master": "Solo nella Rendicontazione"}


def report_xlsx(check: dict, rows: list[dict]) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    header = ["Customer no", "Cliente", "Struttura", "Offerta", "Esito", "Base pagato €", "Obiettivo pagato €", "Altro pagato €", "Totale pagato €",
              "Base previsto €", "Obiettivo previsto €", "Differenza €", "Da verificare"]
    widths = [18, 30, 26, 30, 24, 14, 16, 14, 14, 14, 16, 14, 70]

    def line(r):
        return [r["customer_no"], r["name"], r["structure"] or ", ".join(r["structures"]), r["offer"], STATUS_LABELS[r["status"]], _eur(r["base"]),
                _eur(r["objective"]), _eur(r["other"]), _eur(r["paid_cents"]), _eur(r["expected_base"]), _eur(r["expected_objective"]),
                _eur(r["diff_cents"]), "; ".join(r["issues"])]
    _sheet(wb, "Differenze", header, [line(r) for r in rows if r["different"]], widths)
    _sheet(wb, "Non pagate", header, [line(r) for r in rows if r["status"] == "non_pagata"], widths)
    _sheet(wb, "Solo Rendicontazione", header, [line(r) for r in rows if r["status"] == "solo_master"], widths)
    _sheet(wb, "Tutte", header, [line(r) for r in rows], widths)
    _sheet(wb, "Strutture", ["Struttura", "Gruppo", "Pagate", "Non pagate", "Con differenze", "Produzione per la soglia", "Compenso €"],
           [[s["name"], s["group"] or "", s["paid"], s["unpaid"], s["different"], s["production"], _eur(s["payout_cents"])] for s in check["structures"]],
           [30, 24, 10, 12, 16, 24, 14])
    return _bytes(wb)
