from pipeline.personnel_allocator import compute_month

DEPTS = ["OBJ", "GAD"]
STAFF = [
    {"entity": "KUS", "allocation": {"OBJ": 1.0}, "start_date": "2024-01-01", "base_salary_k": 60},
    {"entity": "ZEN", "allocation": {"GAD": 1.0}, "start_date": "2024-01-01", "base_salary_k": 60},
]


def test_verschmolzene_mitarbeiter_zaehlen_ab_stichtag():
    m = compute_month("NOV", 2027, 1, STAFF, 1000.0, DEPTS, merged_from={"KUS": "2027-01-01"})
    assert m["OBJ"]["eur"] == 1000.0 and m["GAD"]["eur"] == 0.0
    assert "note" not in m


def test_vor_stichtag_greift_nur_das_sicherheitsnetz():
    m = compute_month("NOV", 2026, 12, STAFF, 1000.0, DEPTS, merged_from={"KUS": "2027-01-01"})
    assert m["OBJ"]["eur"] == 500.0 and m["GAD"]["eur"] == 500.0
    assert "Mix des Mandanten" in m["note"]


def test_ohne_kosten_kein_sicherheitsnetz():
    m = compute_month("NOV", 2027, 1, STAFF, 0.0, DEPTS)
    assert m["active_headcount"] == 0


def test_fte_gewichtet_die_kostenstellen():
    staff = [
        {
            "entity": "ZEN",
            "allocation": {"OBJ": 1.0},
            "start_date": "2024-01-01",
            "base_salary_k": 60,
            "fte": 1.0,
        },
        {
            "entity": "ZEN",
            "allocation": {"GAD": 1.0},
            "start_date": "2024-01-01",
            "base_salary_k": 60,
            "fte": 0.125,
        },
    ]
    m = compute_month("ZEN", 2027, 1, staff, 900.0, DEPTS)
    assert m["OBJ"]["eur"] == 800.0 and m["GAD"]["eur"] == 100.0
    assert m["modeled_total_eur"] == 5625.0
