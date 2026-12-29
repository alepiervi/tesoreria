"""Controllo incrociato Rendicontazione / Daily."""
import io
import json
import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from app.integrations import storage
from app.services import commission_check as cc
from tests.test_commissions import beta


@pytest.fixture(autouse=True)
def files(monkeypatch):
    kept = {}
    monkeypatch.setattr(storage, "put_object", lambda path, data, mime: kept.update({path: data}) or path)
    monkeypatch.setattr(storage, "get_object", lambda path: kept[path])
    return kept


def xlsx(*rows, first=None):
    wb = Workbook()
    ws = wb.active
    if first:
        ws.append(first)
        ws = wb.create_sheet("Dati")
    for r in rows:
        ws.append(r)
        for c in ws[ws.max_row]:
            if isinstance(c.value, str):
                c.data_type = "s"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


MASTER = xlsx(
    ["Codice cliente", "Tipo compenso", "Importo", "Offerta"],
    [1001, "Compenso base", 50, "Fibra Casa"], [1001, "Compenso ad Obiettivo", 20.5, "Fibra Casa"],
    ["0001002", "Compenso base", "50,00", "Fibra Casa"], ["0001002", "Compenso ad Obiettivo", "10,00", "Fibra Casa"],
    [1003, "Compenso base", 50, "Fibra Casa"], [1003, "Compenso ad Obiettivo", 20.5, "Fibra Casa"],
    [9999, "Compenso base", 50, "Fibra Casa"], [1005, "Compenso base", 50, None], [1005, "Storno compenso base", -50, None],
    ["Totale", None, 251, None], first=["Copertina"])
DAILY = xlsx(
    ["Customer No.", "Cliente", "Struttura", "Offerta", "Stato", "Data attivazione"],
    [1001, "=Rossi", "Alfa Point", "Fibra Casa XL", "Attivo", "01/11/2026"], [1002, "Bianchi", "ALFA POINT ", "Fibra Casa", "Attivo", "02/11/2026"],
    [1003, "Verdi", "Beta Shop", "Fibra Casa", "Attivo", "03/11/2026"], [1004, "Neri", "Beta Shop", "Fibra Casa", "Attivo", None],
    [1005, "Gialli", "Beta Shop", "Fibra Casa", "Attivo", None], [1006, "Blu", "Beta Shop", "Fibra Casa", "KO", None])


def setup(client, h):
    cid = beta(client, h)
    base = f"/api/companies/{cid}"
    gara = client.post(f"{base}/commission-tariffs", headers=h, json={
        "kind": "committente", "name": "Gara", "valid_from": "2026-11", "rows": [
            {"offer": "Fibra", "base": "50", "tiers": [{"min": 1, "amount": "5"}, {"min": 4, "amount": "20,50"}, {"min": 5, "amount": "99"}]}]}).json()
    table = client.post(f"{base}/commission-tariffs", headers=h, json={
        "kind": "strutture", "name": "Nostra", "valid_from": "2026-11", "rows": [
            {"tiers": [{"min": 1, "amount": "10"}, {"min": 2, "amount": "15"}, {"min": 3, "amount": "30"}]}]}).json()
    return base, gara["id"], table["id"]


def run(client, h, base, first="2026-11", last="2026-11", masters=(MASTER,), dailies=(DAILY,), **options):
    return client.post(f"{base}/commission-checks", headers=h, data={
        "month_from": first, "month_to": last, "options": json.dumps({"master_months": ["2026-11"], **options})},
        files=[*(("master", (f"m{i}.{'xlsx' if d[:2] == b'PK' else 'csv'}", d)) for i, d in enumerate(masters)), *(("daily", (f"d{i}.xlsx", d)) for i, d in enumerate(dailies))])


def both(gara, table, *months):
    return {m: {"gare": [gara] if gara else [], "tables": [table] if table else []} for m in months}


def test_check_amounts_groups_and_files(client, owner):
    base, gara, table = setup(client, owner)
    r = run(client, owner, base, tariffs=both(gara, table, "2026-11"))
    assert r.status_code == 200, r.text
    c = r.json()
    s = c["summary"]
    assert (s["paid"], s["unpaid"], s["only_master"], s["not_expected"], s["different"], s["production"]) == (3, 2, 1, 1, 1, 4)
    assert s["diff_cents"] == -1050 and c["stats"]["master_skipped"] == 1
    by = {x["name"]: x for x in c["structures"]}
    assert by["Alfa Point"]["payout_cents"] == 3000 and by["Beta Shop"]["payout_cents"] == 1000

    url = f"/api/commission-checks/{c['id']}"
    diff = client.get(f"{url}/rows", headers=owner, params={"view": "differenze"}).json()["items"]
    assert [d["code"] for d in diff] == ["1002"] and diff[0]["issues"] == ["Compenso ad obiettivo diverso dalle gare"]
    unpaid = client.get(f"{url}/rows", headers=owner, params={"view": "non_pagate", "structure": "beta shop"}).json()["items"]
    assert {u["code"] for u in unpaid} == {"1004", "1005"}

    # le due strutture collaborano: 3 attivazioni insieme, tutte alla soglia da 3
    g = client.put(f"{base}/commission-structure-groups", headers=owner, json={"groups": [{"name": "Insieme", "members": ["alfa point", "Beta Shop"]}]})
    assert g.status_code == 200, g.text
    c2 = client.post(f"{url}/recalculate", headers=owner, json={"tariffs": both(gara, table, "2026-11")}).json()
    assert {x["name"]: x["payout_cents"] for x in c2["structures"]} == {"Alfa Point": 6000, "Beta Shop": 3000}
    assert c2["summary"]["paid"] == 3 and client.get(f"{url}/rows", headers=owner).json()["total"] == 7

    z = zipfile.ZipFile(io.BytesIO(client.get(f"{url}/export", headers=owner).content))
    assert sorted(z.namelist()) == ["alfa_point_2026-11.xlsx", "beta_shop_2026-11.xlsx"]
    ws = load_workbook(io.BytesIO(z.read("beta_shop_2026-11.xlsx"))).active
    cells = [v for row in ws.iter_rows(values_only=True) for v in row]
    assert "1003" in cells and "1004" not in cells and "1005" not in cells and 70.5 not in cells and 50 not in cells
    alfa = load_workbook(io.BytesIO(z.read("alfa_point_2026-11.xlsx"))).active
    assert next(x for row in alfa.iter_rows() for x in row if x.value == "=Rossi").data_type == "s"
    assert client.get(f"{url}/export", headers=owner, params={"what": "differenze"}).status_code == 200
    assert client.delete(url, headers=owner).status_code == 200
    assert client.get(url, headers=owner).status_code == 404 and client.get(f"{base}/commission-checks", headers=owner).json() == []


def test_mapping_review_and_permissions(client, owner, accountant):
    base, gara, table = setup(client, owner)
    r = run(client, owner, base, review=True).json()
    assert r["needs_mapping"] and r["which"] == "master" and r["mapping"]["importo"] == "Importo" and r["mapping"]["tipo"] == "Tipo compenso"
    r2 = run(client, owner, base, review=True, mappings={"master-0": {"": r["mapping"]}}).json()
    assert r2["which"] == "daily" and r2["mapping"]["codice_cliente"] == "Customer No." and r2["mapping"]["struttura"] == "Struttura"
    assert run(client, accountant, base).status_code == 403
    plain = run(client, owner, base).json()
    assert plain["summary"]["payout_cents"] is None and plain["summary"]["different"] == 0
    bad = client.put(f"{base}/commission-structure-groups", headers=owner, json={"groups": [
        {"name": "A", "members": ["X", "Y"]}, {"name": "B", "members": ["x", "Z"]}]})
    assert bad.status_code == 400


def test_separate_amount_columns_and_conflicts():
    m = cc.read_file("master", "m.xlsx", xlsx(["Codice cliente", "Compenso base", "Compenso ad obiettivo"], [1, 40, 5], [2, 1.234, 0]), None, None)
    m, d = m["tables"][0], None
    assert m["mapping"]["compenso_base"] == "Compenso base" and m["mapping"]["compenso_obiettivo"] == "Compenso ad obiettivo"
    d = cc.read_file("daily", "d.csv", b"Customer no;Struttura\n1;Alfa\n1;Beta\n2;Alfa\n")["tables"][0]
    raw, _ = cc.merge([(m["records"], "2026-11", None)], [(d["records"], 0, None)], ["2026-11"])
    out = cc.compute(raw, ["2026-11"], {"2026-11": {"gare": [], "tables": []}}, [])
    rows = {r["code"]: r for r in out["rows"]}
    assert (rows["1"]["base"], rows["1"]["objective"], rows["2"]["base"]) == (4000, 500, 123)
    assert rows["1"]["structure"] is None and out["summary"]["no_structure"] == 1


def test_draft_from_ai_ignores_bad_values():
    d = cc.drafts_from_ai({"gare": [{"servizi": ["L", "X"], "nome": "G", "dal": "2026-11", "al": "boh", "righe": [
        {"offerta": "Fibra", "base": 50, "soglie": [{"da": 20, "importo": 12.5}, {"da": None, "importo": 3}]}]}]})[0]
    assert d["valid_to"] == "2026-11" and d["services"] == ["L"] and d["rows"][0]["tiers"] == [{"min": 20, "amount_cents": 1250}]


HEAD = ["Codice cliente", "Tipo compenso", "Importo", "Mese pagamento"]
MULTI_DAILY = [xlsx(["Customer no", "Struttura", "Data attivazione"], [1, "Alfa", "05/09/2026"], [2, "Alfa", "06/09/2026"], [3, "Alfa", "07/09/2026"]),
               xlsx(["Customer no", "Struttura", "Data attivazione"], [3, "Alfa", "07/09/2026"], [4, "Alfa", "02/10/2026"], [5, "Alfa", "03/10/2026"])]


def check_multi(client, h, c):
    """1 e 2 pagati a settembre; 3 (attivato a settembre) e 4 pagati a ottobre: soglie separate."""
    assert c["months"] == ["2026-09", "2026-10"] and (c["summary"]["paid"], c["summary"]["unpaid"]) == (4, 1)
    alfa = c["structures"][0]
    assert [(m["paid"], m["production"], m["payout_cents"]) for m in alfa["parts"]] == [(2, 2, 3000), (2, 2, 3000)]
    rows = {r["code"]: r for r in client.get(f"/api/commission-checks/{c['id']}/rows", headers=h).json()["items"]}
    assert rows["3"]["pay_month"] == "2026-10" and rows["3"]["daily_count"] == 1
    assert rows["1"]["pay_month"] == "2026-09" and rows["1"]["paid_cents"] == 7000 and "più mesi" in rows["1"]["issues"][0]
    return rows


def test_more_months_one_file_or_many(client, owner):
    base, _, table = setup(client, owner)
    t = both(None, table, "2026-09", "2026-10")
    one = xlsx(HEAD, [1, "Base", 50, "Settembre 2026"], [2, "Base", 50, "09/2026"], [3, "Base", 50, "ott-26"], [4, "Base", 50, "15/10/2026"],
               [1, "Obiettivo", 20, "ottobre"], [5, "Base", 50, "Novembre 2026"])
    r = run(client, owner, base, "2026-09", "2026-10", [one], MULTI_DAILY, master_months=[None], tariffs=t)
    assert r.status_code == 200, r.text
    rows = check_multi(client, owner, r.json())
    assert r.json()["stats"]["outside"] == 1 and "Novembre 2026" in rows["5"]["issues"][0]
    url = f"/api/commission-checks/{r.json()['id']}"
    assert client.get(f"{url}/rows", headers=owner, params={"month": "2026-10", "view": "pagate"}).json()["total"] == 2
    x = client.get(f"{url}/export", headers=owner, params={"structure": "alfa"})
    assert "alfa_2026-09_2026-10.xlsx" in x.headers["content-disposition"]
    cells = [v for row in load_workbook(io.BytesIO(x.content)).active.iter_rows(values_only=True) for v in row]
    assert "Mese di pagamento" in cells and "Ottobre 2026" in cells and 60 in cells and 50 not in cells
    rep = load_workbook(io.BytesIO(client.get(f"{url}/export", headers=owner, params={"what": "differenze"}).content))
    assert "Soglie delle strutture" in rep.sheetnames

    sep = xlsx(HEAD[:3], [1, "Base", 50], [2, "Base", 50])
    oct_ = xlsx(HEAD[:3], [3, "Base", 50], [4, "Base", 50], [1, "Obiettivo", 20])
    r2 = run(client, owner, base, "2026-09", "2026-10", [sep, oct_], MULTI_DAILY, master_months=["2026-09", "2026-10"], tariffs=t)
    assert r2.status_code == 200, r2.text
    check_multi(client, owner, r2.json())

    ask = run(client, owner, base, "2026-09", "2026-10", [sep], MULTI_DAILY, master_months=[None]).json()
    assert ask["needs_mapping"] and "mese" in ask["required"] and ask["key"] == "master-0"
    assert run(client, owner, base, "2026-09", "2026-10", [sep, sep], MULTI_DAILY, master_months=["2026-09", "2026-10"]).status_code == 400
    assert run(client, owner, base, "2026-10", "2026-09").status_code == 400


def test_gara_changes_by_month():
    raw, _ = cc.merge([([{"codice_cliente": 1, "tipo": "base", "importo": 50}], "2026-09", None), ([{"codice_cliente": 2, "tipo": "base", "importo": 50}], "2026-10", None)],
                      [([{"codice_cliente": 1, "struttura": "A"}, {"codice_cliente": 2, "struttura": "A"}], 0, None)], ["2026-09", "2026-10"])
    g = lambda base: {"gare": [{"id": "g", "name": "G", "rows": [{"offer": "", "base_cents": base, "tiers": []}]}], "tables": []}  # noqa: E731
    rows = cc.compute(raw, ["2026-09", "2026-10"], {"2026-09": g(5000), "2026-10": g(6000)}, [])["rows"]
    assert [r["diff_cents"] for r in rows] == [0, -1000]


def test_old_single_month_check_still_opens(client, owner):
    import asyncio
    from app.db import get_db
    base, gara, table = setup(client, owner)
    c = run(client, owner, base, tariffs=both(gara, table, "2026-11")).json()
    db = get_db()

    async def age():
        await db.commission_checks.update_one({"id": c["id"]}, {
            "$set": {"gara": c["tariffs"]["2026-11"]["gare"][0], "table": c["tariffs"]["2026-11"]["tables"][0]},
            "$unset": {"months": "", "tariffs": "", "has_gara": "", "has_table": ""}})
        await db.commission_checks.update_one({"id": c["id"]}, {"$unset": {f"structures.{i}.parts": "" for i in range(len(c["structures"]))}})
        await db.commission_check_rows.update_many({}, {"$unset": {"service": "", "daily_service": "", "gara": "", "pay_months": "", "pay_month": "", "month": "", "outside_months": ""}})
    asyncio.run(age())
    url = f"/api/commission-checks/{c['id']}"
    assert client.get(url, headers=owner).json()["months"] == ["2026-11"]
    for params in ({}, {"what": "differenze"}):
        assert client.get(f"{url}/export", headers=owner, params=params).status_code == 200
    again = client.post(f"{url}/recalculate", headers=owner, json={"tariffs": both(gara, table, "2026-11")}).json()
    assert again["summary"] == c["summary"]


def book(**sheets):
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


SERVICE_MASTER = book(
    Riepilogo=[["Totali", "x"], ["a", 1]],
    F_1=[HEAD[:3], [1, "Base", 50], [2, "Base", 50]], M_1=[HEAD[:3], [3, "Base", 5]],
    L_1=[HEAD[:3], [11, "Base", 30], [12, "Base", 30], [2, "Base", 30]], G_1=[["Codice cliente", "Compenso base", "Compenso ad obiettivo"], [11, 20, 0]])


def tariff(client, h, base, kind, name, services, rows, **more):
    r = client.post(f"{base}/commission-tariffs", headers=h, json={"kind": kind, "name": name, "valid_from": "2026-11", "services": services, "rows": rows, **more})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_more_gare_with_service_sheets(client, owner):
    base = f"/api/companies/{beta(client, owner)}"
    tel = tariff(client, owner, base, "committente", "Fastweb Telefonia", ["F", "M"], [
        {"service": "F", "base": "50", "tiers": [{"min": 3, "amount": "9"}]}, {"service": "M", "base": "5", "tiers": [{"min": 2, "amount": "9"}]}], count_by="service")
    ene = tariff(client, owner, base, "committente", "Fastweb Energia", ["L", "G"], [
        {"service": "L", "base": "30", "tiers": [{"min": 4, "amount": "2"}]}, {"service": "G", "base": "20", "tiers": [{"min": 5, "amount": "9"}]}])
    t_tel = tariff(client, owner, base, "strutture", "Tel", ["F", "M"], [{"tiers": [{"min": 1, "amount": "10"}, {"min": 3, "amount": "12"}]}])
    t_ene = tariff(client, owner, base, "strutture", "Ene", ["L", "G"], [{"tiers": [{"min": 1, "amount": "4"}, {"min": 4, "amount": "7"}]}])
    # il Daily non ha fogli: il servizio viene dalla Rendicontazione; il codice 2 è pagato sia in Fisso sia in Luce
    daily = xlsx(["Customer no", "Struttura", "Offerta"], *[[c, "Alfa", None] for c in (1, 2, 3, 11, 12)], [13, "Alfa", "Luce Casa"])
    r = run(client, owner, base, masters=[SERVICE_MASTER], dailies=[daily], tariffs={"2026-11": {"gare": [tel, ene], "tables": [t_tel, t_ene]}})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["stats"]["ignored_sheets"] == ["m0.xlsx: Riepilogo"]
    assert (c["summary"]["paid"], c["summary"]["unpaid"]) == (7, 1)
    alfa = c["structures"][0]
    assert {p["label"]: (p["production"], p["payout_cents"]) for p in alfa["parts"]} == {"Telefonia": (3, 3600), "Energia": (4, 2800)}
    rows = {(x["code"], x["service"]): x for x in client.get(f"/api/commission-checks/{c['id']}/rows", headers=owner).json()["items"]}
    assert rows[("1", "F")]["diff_cents"] == 0 and rows[("3", "M")]["diff_cents"] == 0 and rows[("1", "F")]["gara"] == "Fastweb Telefonia"
    assert rows[("2", "F")]["payout_cents"] == 1200 and rows[("2", "L")]["payout_cents"] == 700
    assert rows[("12", "L")]["diff_cents"] == -200 and rows[("11", "G")]["diff_cents"] == 0
    assert rows[("13", "L")]["status"] == "non_pagata" and rows[("13", "L")]["expected_cents"] == 3200
    url = f"/api/commission-checks/{c['id']}"
    assert client.get(f"{url}/rows", headers=owner, params={"service": "L"}).json()["total"] == 4
    ws = load_workbook(io.BytesIO(client.get(f"{url}/export", headers=owner, params={"structure": "alfa"}).content)).active
    cells = [v for row in ws.iter_rows(values_only=True) for v in row]
    assert "Produzione - Energia" in cells and "Luce" in cells and 64 in cells and "Fastweb Energia" not in cells
    assert client.get(f"{url}/export", headers=owner, params={"what": "differenze"}).status_code == 200


def test_daily_with_sheets_and_wrong_service():
    def rec(code, **k):
        return {"codice_cliente": code, **k}
    raw, _ = cc.merge([([rec(1, tipo="base", importo=5), rec(2, tipo="base", importo=5)], "2026-11", "L")],
                      [([rec(1, struttura="A")], 0, "G"), ([rec(2, struttura="A")], 0, "L"), ([rec(2, struttura="A")], 0, "F")], ["2026-11"])
    got = {(r["code"], r["service"]): (r["payments"], r["daily_service"]) for r in raw}
    assert got == {("1", "L"): (1, "Gas"), ("2", "L"): (1, None), ("2", "F"): (0, None)}


def test_letters_are_drafts_until_confirmed(client, owner, monkeypatch):
    from app.routers import commission_checks as router

    class FakeAI:
        async def read_document(self, data, mime, prompt):
            month = None if b"senza" in data else "2026-11"
            return {"gare": [{"nome": "Fastweb Energia", "dal": month, "al": None, "servizi": ["L", "G"], "conteggio": "totale",
                              "righe": [{"offerta": "", "servizio": None, "base": 30, "soglie": [{"da": 10, "importo": 5}]}]}]}
    monkeypatch.setattr(router, "get_ai", lambda: FakeAI())
    base = f"/api/companies/{beta(client, owner)}"
    send = lambda data: client.post(f"{base}/commission-tariffs/read-pdf", headers=owner, files={"file": ("g.pdf", data)})  # noqa: E731
    d = send(b"%PDF uno").json()[0]
    assert d["status"] == "bozza" and d["valid_to"] == "2026-11"
    assert send(b"%PDF uno").status_code == 400
    use = {"2026-11": {"gare": [d["id"]], "tables": []}}
    assert run(client, owner, base, tariffs=use).status_code == 400
    assert client.post(f"/api/commission-tariffs/{d['id']}/confirm", headers=owner).status_code == 200
    assert run(client, owner, base, tariffs=use).status_code == 200
    nomonth = send(b"%PDF senza mese").json()[0]
    assert client.post(f"/api/commission-tariffs/{nomonth['id']}/confirm", headers=owner).status_code == 400


def unified(client, h, check):
    r = client.get(f"/api/commission-checks/{check['id']}/export", headers=h, params={"what": "rendicontazione"})
    assert r.status_code == 200, r.text
    return load_workbook(io.BytesIO(r.content))


def test_master_with_structure_column(client, owner):
    base = f"/api/companies/{beta(client, owner)}"
    wb = load_workbook(io.BytesIO(MASTER))
    ws = wb["Dati"]
    ws.insert_rows(1, 2)  # intestazione non in prima riga
    ws["F20"].number_format = "0.00"  # cella solo formattata: non deve spostare la colonna
    ws["C13"] = "=SUM(C4:C12)"
    ws.auto_filter.ref = "A3:D12"
    buf = io.BytesIO()
    wb.save(buf)
    daily = xlsx(["Customer No.", "Struttura"], [1001, "Alfa Point"], [1002, "ALFA POINT "], [1003, "Beta Shop"], [1005, "Beta Shop"], [1005, "=Gamma"])
    c = run(client, owner, base, masters=[buf.getvalue()], dailies=[daily]).json()
    out = unified(client, owner, c)
    assert out.sheetnames == ["Sheet", "Dati"] and out["Sheet"]["A1"].value == "Copertina"
    ws = out["Dati"]
    assert ws["E3"].value == "Struttura" and ws.auto_filter.ref == "A3:E12" and ws["C13"].value == "=SUM(C4:C12)"
    got = [ws.cell(i, 5).value for i in range(4, 14)]
    assert got[:7] == ["Alfa Point"] * 4 + ["Beta Shop"] * 2 + ["Non trovata nel Daily"]
    assert got[7] == got[8] == "Da verificare: Beta Shop / =Gamma" and got[9] is None
    assert ws["A6"].value == "0001002" and ws["E10"].fill.fgColor.rgb.endswith("FCE4D6")


def test_master_unified_from_more_files(client, owner):
    base = f"/api/companies/{beta(client, owner)}"
    second = book(L_1=[HEAD[:3], [13, "Base", 30]], F_1=[["Codice cliente", "Nota", "Importo"], [2, "x", 50]])
    daily = book(F_1=[["Customer no", "Struttura"], [1, "Alfa"], [2, "Beta"]], L_1=[["Customer no", "Struttura"], [2, "Gamma"], [13, "Alfa"]])
    csv = b"Codice cliente;Importo\n0011;20\n"
    r = run(client, owner, base, "2026-10", "2026-11", [SERVICE_MASTER, second, csv], [daily], master_months=["2026-10", "2026-11", "2026-11"])
    assert r.status_code == 200 and "needs_mapping" not in r.json(), r.text
    out = unified(client, owner, r.json())
    assert out.sheetnames == ["F_1", "M_1", "L_1", "G_1", "F_11", "Rendicontazione"]
    rows = lambda s: [list(x) for x in out[s].iter_rows(values_only=True)]  # noqa: E731
    assert rows("L_1")[0][3:] == ["Struttura", "File di origine"]
    assert rows("L_1")[3:] == [[2, "Base", 30, "Gamma", "m0.xlsx"], [13, "Base", 30, "Alfa", "m1.xlsx"]]
    assert rows("F_1")[2][3] == "Beta" and rows("F_11")[1] == [2, "x", 50, "Beta", "m1.xlsx"]
    assert rows("Rendicontazione")[1][0] == "0011"


def test_check_survives_storage_failure(client, owner, monkeypatch):
    def broken(*a):
        raise RuntimeError("giù")
    monkeypatch.setattr(storage, "put_object", broken)
    base = f"/api/companies/{beta(client, owner)}"
    c = run(client, owner, base).json()
    assert c["summary"]["paid"] == 3 and c["master_files"] == []
    assert client.get(f"/api/commission-checks/{c['id']}/export", headers=owner, params={"what": "rendicontazione"}).status_code == 400
