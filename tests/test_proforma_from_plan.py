import json

import pytest

from pipeline.generate_proforma_from_plan import main
from pipeline.susa_reader import read_susa_folder

KOPF = "Zeile;Jan;Feb;Mär;Apr;Mai;Jun;Jul;Aug;Sep;Okt;Nov;Dez;Abschluss\n"


def _zuordnung(tmp_path, zeilen):
    m = {
        "firma": "Demo GmbH",
        "mandant": "1",
        "berater": "2",
        "jahr": 2027,
        "wj_beginn": "20270101",
        "zeilen": zeilen,
    }
    p = tmp_path / "zuordnung.json"
    p.write_text(json.dumps(m), encoding="utf-8")
    return p


def test_plan_wird_zu_lesbaren_pf_susas(tmp_path):
    plan = tmp_path / "plan.csv"
    plan.write_text(
        KOPF
        + "Umsatz;"
        + ";".join(["1000"] * 12)
        + ";0\n"
        + "Personal;"
        + ";".join(["600"] * 12)
        + ";1.200,00\n",
        encoding="utf-8",
    )
    zuo = _zuordnung(
        tmp_path,
        {
            "Umsatz": [{"konto": "8400", "bezeichnung": "Erlöse", "seite": "haben"}],
            "Personal": [
                {"konto": "4120", "bezeichnung": "Gehälter", "seite": "soll", "anteil": 0.75},
                {"konto": "4130", "bezeichnung": "Soziales", "seite": "soll", "anteil": 0.25},
            ],
        },
    )
    out = tmp_path / "susa"
    assert main(["--plan", str(plan), "--mapping", str(zuo), "--out", str(out)]) == 0

    perioden = read_susa_folder(out, "X")
    assert sorted(perioden) == [f"2027-{m:02d}" for m in range(1, 13)]
    assert all(p["is_forecast"] for p in perioden.values())
    jan = perioden["2027-01"]["accounts"]
    assert jan["8400"]["period_haben"] == pytest.approx(1000)
    assert jan["4120"]["period_soll"] == pytest.approx(450)
    dez = perioden["2027-12"]["accounts"]
    # Abschluss-Spalte landet im Dezember
    assert dez["4120"]["period_soll"] + dez["4130"]["period_soll"] == pytest.approx(1800)


def test_fehlende_zuordnung_bricht_ab(tmp_path):
    plan = tmp_path / "plan.csv"
    plan.write_text(
        KOPF + "Umsatz;" + ";".join(["1"] * 12) + ";0\nNeu;" + ";".join(["1"] * 12) + ";0\n",
        encoding="utf-8",
    )
    zuo = _zuordnung(
        tmp_path, {"Umsatz": [{"konto": "8400", "bezeichnung": "E", "seite": "haben"}]}
    )
    with pytest.raises(SystemExit, match="ohne Zuordnung"):
        main(["--plan", str(plan), "--mapping", str(zuo), "--out", str(tmp_path / "o")])


def test_bilanz_mit_eb_und_salden_geht_auf(tmp_path):
    plan = tmp_path / "plan.csv"
    plan.write_text(KOPF + "Umsatz;" + ";".join(["100"] * 12) + ";0\n", encoding="utf-8")
    bilanz = tmp_path / "bilanz.csv"
    # Kasse wächst um den Umsatz, Eigenkapital bleibt konstant
    kasse = ";".join(str(1000 + 100 * m) for m in range(1, 13))
    bilanz.write_text(
        "Position;Eröffnung;"
        + ";".join(f"M{m}" for m in range(1, 13))
        + "\n"
        + f"Kasse;1000;{kasse}\n"
        + "Eigenkapital;1000;"
        + ";".join(["1000"] * 12)
        + "\n",
        encoding="utf-8",
    )
    zuo = tmp_path / "zuordnung.json"
    zuo.write_text(
        json.dumps(
            {
                "firma": "Demo GmbH",
                "mandant": "1",
                "berater": "2",
                "jahr": 2027,
                "wj_beginn": "20270101",
                "zeilen": {"Umsatz": [{"konto": "8400", "bezeichnung": "E", "seite": "haben"}]},
                "bilanz": {
                    "Kasse": [{"konto": "1200", "bezeichnung": "Bank", "seite": "aktiva"}],
                    "Eigenkapital": [{"konto": "0800", "bezeichnung": "EK", "seite": "passiva"}],
                },
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "susa"
    args = ["--plan", str(plan), "--bilanz", str(bilanz), "--mapping", str(zuo), "--out", str(out)]
    assert main(args) == 0

    perioden = read_susa_folder(out, "X")
    jan = perioden["2027-01"]["accounts"]
    assert jan["1200"]["eb_soll"] == pytest.approx(1000)
    assert jan["0800"]["eb_haben"] == pytest.approx(1000)
    assert jan["1200"]["period_soll"] == pytest.approx(100)
    dez = perioden["2027-12"]["accounts"]
    assert dez["1200"]["saldo_soll"] == pytest.approx(2200)


def test_bilanz_die_nicht_aufgeht_schlaegt_fehl(tmp_path):
    plan = tmp_path / "plan.csv"
    plan.write_text(KOPF + "Umsatz;" + ";".join(["100"] * 12) + ";0\n", encoding="utf-8")
    bilanz = tmp_path / "bilanz.csv"
    bilanz.write_text(
        "Position;Eröffnung;"
        + ";".join(f"M{m}" for m in range(1, 13))
        + "\n"
        + "Kasse;1000;"
        + ";".join(["1000"] * 12)
        + "\n"
        + "Eigenkapital;1000;"
        + ";".join(["1000"] * 12)
        + "\n",
        encoding="utf-8",
    )
    zuo = tmp_path / "zuordnung.json"
    zuo.write_text(
        json.dumps(
            {
                "firma": "D",
                "mandant": "1",
                "berater": "2",
                "jahr": 2027,
                "wj_beginn": "20270101",
                "zeilen": {"Umsatz": [{"konto": "8400", "bezeichnung": "E", "seite": "haben"}]},
                "bilanz": {
                    "Kasse": [{"konto": "1200", "bezeichnung": "Bank", "seite": "aktiva"}],
                    "Eigenkapital": [{"konto": "0800", "bezeichnung": "EK", "seite": "passiva"}],
                },
            }
        ),
        encoding="utf-8",
    )
    args = [
        "--plan",
        str(plan),
        "--bilanz",
        str(bilanz),
        "--mapping",
        str(zuo),
        "--out",
        str(tmp_path / "o"),
    ]
    assert main(args) == 1


def test_runden_auf_100_mit_kasse_als_ausgleich(tmp_path):
    from pipeline.generate_proforma_from_plan import abstimmung, runde

    guv = {"8400": {"bezeichnung": "E", "soll": [-1234.56] * 12}}
    bilanz = {
        "1200": {
            "bezeichnung": "Bank",
            "eb": 1049.99,
            "saldo": [1049.99 + 1234.56 * (m + 1) for m in range(12)],
        },
        "0800": {"bezeichnung": "EK", "eb": -1049.99, "saldo": [-1049.99] * 12},
    }
    runde(guv, bilanz, 100, "1200")
    alle = guv["8400"]["soll"] + [
        bilanz["1200"]["eb"],
        *bilanz["1200"]["saldo"],
        bilanz["0800"]["eb"],
    ]
    assert all(abs(v / 100 - round(v / 100)) < 1e-9 for v in alle)
    assert abs(sum(guv["8400"]["soll"]) + 14814.72) <= 50
    assert all(abs(x) < 0.005 for x in abstimmung(guv, bilanz))


def test_konten_mit_unterkonto(tmp_path):
    """DATEV-Mandanten mit Unterkonten („4400 00“) dürfen nicht abbrechen."""
    plan = tmp_path / "plan.csv"
    plan.write_text(
        KOPF
        + "Umsatz;"
        + ";".join(["1000"] * 12)
        + ";0\nILV;"
        + ";".join(["200"] * 12)
        + ";0\nPersonal;"
        + ";".join(["600"] * 12)
        + ";0\n",
        encoding="utf-8",
    )
    zuo = _zuordnung(
        tmp_path,
        {
            "Umsatz": [{"konto": "4400 01", "bezeichnung": "Software", "seite": "haben"}],
            "ILV": [{"konto": "4400 00", "bezeichnung": "Verwaltung", "seite": "haben"}],
            "Personal": [{"konto": "6020 00", "bezeichnung": "Gehälter", "seite": "soll"}],
        },
    )
    out = tmp_path / "susa"
    assert main(["--plan", str(plan), "--mapping", str(zuo), "--out", str(out)]) == 0
    text = next(out.glob("*_1_pf.csv")).read_text(encoding="utf-8")
    zeilen = [
        z.split(";")[0] for z in text.splitlines() if z.startswith('"4') or z.startswith('"6')
    ]
    assert zeilen == ['"4400 00"', '"4400 01"', '"6020 00"']
