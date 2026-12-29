"""Controllo incrociato Rendicontazione / Daily."""
import io
import json
import zipfile

from openpyxl import Workbook, load_workbook

from app.services import commission_check as cc
from tests.test_commissions import beta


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


def run(client, h, base, **data):
    return client.post(f"{base}/commission-checks", headers=h, data={"month": "2026-11", **data},
                       files={"master": ("rendicontazione.xlsx", MASTER), "daily": ("daily.xlsx", DAILY)})


def test_check_amounts_groups_and_files(client, owner):
    base, gara, table = setup(client, owner)
    r = run(client, owner, base, gara_id=gara, table_id=table)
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
    c2 = client.post(f"{url}/recalculate", headers=owner, json={"gara_id": gara, "table_id": table}).json()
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
    r = run(client, owner, base, review="true").json()
    assert r["needs_mapping"] and r["which"] == "master" and r["mapping"]["importo"] == "Importo" and r["mapping"]["tipo"] == "Tipo compenso"
    r2 = run(client, owner, base, review="true", master_mapping=json.dumps(r["mapping"])).json()
    assert r2["which"] == "daily" and r2["mapping"]["codice_cliente"] == "Customer No." and r2["mapping"]["struttura"] == "Struttura"
    assert run(client, accountant, base).status_code == 403
    plain = run(client, owner, base).json()
    assert plain["summary"]["payout_cents"] is None and plain["summary"]["different"] == 0
    bad = client.put(f"{base}/commission-structure-groups", headers=owner, json={"groups": [
        {"name": "A", "members": ["X", "Y"]}, {"name": "B", "members": ["x", "Z"]}]})
    assert bad.status_code == 400


def test_separate_amount_columns_and_conflicts():
    m = cc.read_file("master", "m.xlsx", xlsx(["Codice cliente", "Compenso base", "Compenso ad obiettivo"], [1, 40, 5], [2, 1.234, 0]), None, None)
    assert m["mapping"]["compenso_base"] == "Compenso base" and m["mapping"]["compenso_obiettivo"] == "Compenso ad obiettivo"
    d = cc.read_file("daily", "d.csv", b"Customer no;Struttura\n1;Alfa\n1;Beta\n2;Alfa\n", None, None)
    raw, _ = cc.merge(m["records"], d["records"])
    out = cc.compute(raw, None, None, [])
    rows = {r["code"]: r for r in out["rows"]}
    assert (rows["1"]["base"], rows["1"]["objective"], rows["2"]["base"]) == (4000, 500, 123)
    assert rows["1"]["structure"] is None and out["summary"]["no_structure"] == 1


def test_draft_from_ai_ignores_bad_values():
    d = cc.draft_from_ai({"nome": "G", "dal": "2026-11", "al": "boh", "righe": [
        {"offerta": "Fibra", "base": 50, "soglie": [{"da": 20, "importo": 12.5}, {"da": None, "importo": 3}]}]})
    assert d["valid_to"] is None and d["rows"][0]["tiers"] == [{"min": 20, "amount_cents": 1250}]
