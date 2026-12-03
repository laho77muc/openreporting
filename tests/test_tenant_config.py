"""Tests für tenant.json-Loading + Schema-Validierung.

Lädt jedes Beispiel aus examples/ und stellt sicher, dass die echten
Tenant-Configs (in Tenants/<tid>/config/) durch den Validator kommen.
Schema-Drift in tenant.json ist sonst eine Quelle für silent broken
Pipeline-Runs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pipeline.tenant_config import TenantConfigError, load_tenant


def _load_with_explicit_file(path) -> object:
    """Lädt eine tenant.json über REPORTING_TENANT_FILE-Override.
    Liest tid aus der Datei, um den Cross-Check in load_tenant zu erfüllen."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    tid = raw.get("tenant_id", "x")
    os.environ["REPORTING_TENANT_FILE"] = str(path)
    try:
        return load_tenant(tid)
    finally:
        os.environ.pop("REPORTING_TENANT_FILE", None)


_EXAMPLES = sorted((Path(__file__).resolve().parent.parent / "examples").glob("*/tenant.json"))


@pytest.mark.parametrize("path", _EXAMPLES, ids=[p.parent.name for p in _EXAMPLES])
def test_examples_load_and_validate(path):
    """Jedes mitgelieferte Beispiel muss valide laden — sonst kann ein neuer
    Mandant nicht von der Vorlage starten."""
    cfg = _load_with_explicit_file(path)
    assert cfg.tenant_id == path.parent.name
    assert cfg.entity_ids(), f"keine Entities in {path}"


def test_examples_exist():
    assert _EXAMPLES, "examples/*/tenant.json fehlt"


def test_real_tenant_configs_load(tenants_root):
    """Alle echten <tid>/config/tenant.json müssen valide laden.
    Ein durchgefallener Tenant würde am nächsten Pipeline-Run scheitern."""
    failures = []
    for tdir in sorted(tenants_root.iterdir()):
        if not tdir.is_dir() or tdir.name.startswith("."):
            continue
        tfile = tdir / "config" / "tenant.json"
        if not tfile.is_file():
            continue
        try:
            cfg = _load_with_explicit_file(tfile)
            assert cfg.tenant_id == tdir.name
            assert cfg.entity_ids()
        except (TenantConfigError, AssertionError) as exc:
            failures.append(f"{tdir.name}: {exc}")
    assert not failures, "tenant.json-Validierung fehlgeschlagen:\n" + "\n".join(failures)


def test_invalid_schema_version_rejected(tmp_path):
    """schema_version != 1 muss abgelehnt werden."""
    p = tmp_path / "tenant.json"
    p.write_text(
        json.dumps(
            {
                "schema_version": 99,
                "tenant_id": "x",
                "entities": [{"id": "X", "name": "X"}],
            }
        )
    )
    with pytest.raises(TenantConfigError, match="schema_version"):
        _load_with_explicit_file(p)


def test_missing_tenant_id_rejected(tmp_path):
    p = tmp_path / "tenant.json"
    p.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entities": [{"id": "X", "name": "X"}],
            }
        )
    )
    with pytest.raises(TenantConfigError):
        _load_with_explicit_file(p)


# ─── Varianten-Overlay (Vorschau-Builds) ────────────────────────────────


def _minimal_tenant(**extra) -> dict:
    """Kleinste valide tenant.json — Basis für die Variant-Tests."""
    base = {
        "schema_version": 1,
        "tenant_id": "x",
        "company_name": "X GmbH",
        "entities": [{"id": "X", "name": "X"}],
        "guv_positions": [
            {"id": "umsatz", "name": "Umsatzerlöse", "accounts": ["8000-8599"], "sign": "credit"}
        ],
        "features": {"forecast": True, "gesamtleistung": False},
    }
    base.update(extra)
    return base


def _write(tmp_path, raw: dict):
    p = tmp_path / "tenant.json"
    p.write_text(json.dumps(raw), encoding="utf-8")
    return p


def _load_variant(path, variant: str):
    os.environ["REPORTING_TENANT_FILE"] = str(path)
    try:
        return load_tenant("x", variant=variant)
    finally:
        os.environ.pop("REPORTING_TENANT_FILE", None)


def test_variant_overlays_features(tmp_path):
    """Ein Variant-Block schaltet Flags um — inklusive Keys, die in features
    noch gar nicht existieren (neue, nicht ausgerollte Sektion)."""
    p = _write(
        tmp_path,
        _minimal_tenant(
            variants={"next": {"features": {"gesamtleistung": True, "ukv_hk_model": True}}}
        ),
    )
    cfg = _load_variant(p, "next")
    assert cfg.variant == "next"
    assert cfg.features["gesamtleistung"] is True
    assert cfg.features["ukv_hk_model"] is True  # war vorher nicht in features
    assert cfg.features["forecast"] is True  # unangetastet


def test_without_variant_flags_stay_prod(tmp_path):
    """Ohne --variant bleibt die Prod-Config unberührt — der Block ist inert."""
    p = _write(tmp_path, _minimal_tenant(variants={"next": {"features": {"gesamtleistung": True}}}))
    cfg = _load_variant(p, "")
    assert cfg.variant == ""
    assert cfg.features["gesamtleistung"] is False
    assert "ukv_hk_model" not in cfg.features


def test_unknown_variant_rejected(tmp_path):
    """Vertipper darf nicht still ein Prod-identisches Dashboard ins
    Vorschau-Verzeichnis schreiben."""
    p = _write(tmp_path, _minimal_tenant(variants={"next": {"features": {}}}))
    with pytest.raises(TenantConfigError, match="bogus"):
        _load_variant(p, "bogus")


def test_variant_without_any_variants_block_rejected(tmp_path):
    p = _write(tmp_path, _minimal_tenant())
    with pytest.raises(TenantConfigError, match="nicht in tenant.variants"):
        _load_variant(p, "next")


@pytest.mark.parametrize("bad_name", ["../etc", "Next", "a b", "x" * 33, ""])
def test_invalid_variant_names_rejected(tmp_path, bad_name):
    """Variant-Namen landen als Verzeichnis im Web-Root — keine Pfadtrenner,
    kein Whitespace, keine Großbuchstaben."""
    p = _write(tmp_path, _minimal_tenant(variants={bad_name: {"features": {}}}))
    with pytest.raises(TenantConfigError, match="Name muss"):
        _load_variant(p, "")


def test_variant_cache_keyed_by_variant(tmp_path):
    """Prod- und Variant-Config im selben Prozess dürfen sich nicht gegenseitig
    aus dem Cache verdrängen."""
    p = _write(tmp_path, _minimal_tenant(variants={"next": {"features": {"gesamtleistung": True}}}))
    prod = _load_variant(p, "")
    nxt = _load_variant(p, "next")
    prod_again = _load_variant(p, "")
    assert prod.features["gesamtleistung"] is False
    assert nxt.features["gesamtleistung"] is True
    assert prod_again.features["gesamtleistung"] is False


# ─── Gesamtleistungs-Kategorien (§ 275 Abs. 2 Nr. 2 + 3) ────────────────


def test_inventory_categories_accepted_explicitly(tmp_path):
    """Explizite category-Angabe muss durchkommen — sonst würde die Position
    per Inferenz als other_income einsortiert und stünde im falschen Block."""
    p = _write(
        tmp_path,
        _minimal_tenant(
            guv_positions=[
                {
                    "id": "bv",
                    "name": "Bestandsveränderung UE/FE",
                    "category": "inventory_change",
                    "accounts": ["8960-8989"],
                    "sign": "credit",
                },
                {
                    "id": "ael",
                    "name": "Andere aktivierte Eigenleistungen",
                    "category": "own_work_capitalized",
                    "accounts": ["8990-8999"],
                    "sign": "credit",
                },
            ]
        ),
    )
    cats = {c["id"]: c["category"] for c in _load_variant(p, "").guv_positions_categorized()}
    assert cats == {"bv": "inventory_change", "ael": "own_work_capitalized"}


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Bestandsveränderung UE/FE", "inventory_change"),
        ("Bestandsveränderungen fertige Erzeugnisse", "inventory_change"),
        ("Andere aktivierte Eigenleistungen", "own_work_capitalized"),
        ("Sonstige betriebliche Erträge", "other_income"),
        ("Umsatzerlöse", "revenue"),
    ],
)
def test_inventory_categories_inferred_from_name(tmp_path, name, expected):
    """Ohne explizite category greift die Heuristik. Die beiden neuen Fälle
    müssen VOR dem generischen credit→other_income-Zweig gezogen werden."""
    p = _write(
        tmp_path,
        _minimal_tenant(
            guv_positions=[{"id": "p", "name": name, "accounts": ["1"], "sign": "credit"}]
        ),
    )
    cat = _load_variant(p, "").guv_positions_categorized()[0]["category"]
    assert cat == expected


# ─── cost_center_splits + inventory_offset (Stufe 3) ────────────────────


def _tenant_with_ukv(**ukv_extra) -> dict:
    ukv = {
        "buckets": [
            {"id": "pexCOGS", "label": "HK", "kind": "cogs"},
            {"id": "pexOPS", "label": "Ops", "kind": "ops"},
        ],
        "cost_center_mapping": {},
        "position_mapping": {},
    }
    ukv.update(ukv_extra)
    return _minimal_tenant(
        cost_centers=[{"id": "OPS", "label": "Operations"}],
        guv_positions=[
            {"id": "umsatz", "name": "Umsatzerlöse", "accounts": ["8000"], "sign": "credit"},
            {
                "id": "bv",
                "name": "Bestandsveränderung UE/FE",
                "category": "inventory_change",
                "accounts": ["8960"],
                "sign": "credit",
            },
            {"id": "material", "name": "Material", "accounts": ["3000"], "sign": "debit"},
        ],
        ukv_buckets=ukv,
    )


def test_cost_center_split_accepted(tmp_path):
    p = _write(
        tmp_path,
        _tenant_with_ukv(
            cost_center_splits=[{"cost_center": "OPS", "shares": {"pexCOGS": 0.5, "pexOPS": 0.5}}]
        ),
    )
    cfg = _load_variant(p, "")
    assert cfg.cost_center_splits()[0]["cost_center"] == "OPS"


def test_cost_center_split_conflicting_with_mapping_rejected(tmp_path):
    """Gemappt UND gesplittet würde das Personal doppelt zählen."""
    p = _write(
        tmp_path,
        _tenant_with_ukv(
            cost_center_mapping={"OPS": "pexOPS"},
            cost_center_splits=[{"cost_center": "OPS", "shares": {"pexCOGS": 0.5, "pexOPS": 0.5}}],
        ),
    )
    with pytest.raises(TenantConfigError, match="gemappt ODER gesplittet"):
        _load_variant(p, "")


def test_cost_center_split_shares_must_sum_to_one(tmp_path):
    p = _write(
        tmp_path,
        _tenant_with_ukv(
            cost_center_splits=[{"cost_center": "OPS", "shares": {"pexCOGS": 0.4, "pexOPS": 0.4}}]
        ),
    )
    with pytest.raises(TenantConfigError, match="Σ shares"):
        _load_variant(p, "")


def test_cost_center_split_unknown_bucket_rejected(tmp_path):
    p = _write(
        tmp_path,
        _tenant_with_ukv(cost_center_splits=[{"cost_center": "OPS", "shares": {"pexNOPE": 1.0}}]),
    )
    with pytest.raises(TenantConfigError, match="kein bekannter Bucket"):
        _load_variant(p, "")


def test_inventory_offset_accepted(tmp_path):
    p = _write(
        tmp_path, _tenant_with_ukv(inventory_offset={"bucket": "pexCOGS", "positions": ["bv"]})
    )
    off = _load_variant(p, "").inventory_offset()
    assert off == [{"bucket": "pexCOGS", "positions": ["bv"]}]


def test_inventory_offset_double_count_rejected(tmp_path):
    """Position gleichzeitig als Aufwand gemappt und als Aktivierungsabzug —
    das zählt sie zweimal."""
    p = _write(
        tmp_path,
        _tenant_with_ukv(
            position_mapping={"bv": "pexCOGS"},
            inventory_offset={"bucket": "pexCOGS", "positions": ["bv"]},
        ),
    )
    with pytest.raises(TenantConfigError, match="doppelt"):
        _load_variant(p, "")


def test_variant_can_override_ukv_buckets(tmp_path):
    """Der Pilot braucht die neue Bucket-Struktur NUR in der Vorschau — Prod
    muss unverändert bleiben."""
    base = _tenant_with_ukv(cost_center_mapping={"OPS": "pexOPS"})
    base["variants"] = {
        "next": {
            "ukv_buckets": {
                "cost_center_mapping": {},
                "cost_center_splits": [
                    {"cost_center": "OPS", "shares": {"pexCOGS": 0.6, "pexOPS": 0.4}}
                ],
            }
        }
    }
    p = _write(tmp_path, base)
    prod = _load_variant(p, "")
    assert prod.cost_center_to_bucket() == {"OPS": "pexOPS"}
    assert prod.cost_center_splits() == []
    nxt = _load_variant(p, "next")
    assert nxt.cost_center_to_bucket() == {}
    assert nxt.cost_center_splits()[0]["shares"]["pexCOGS"] == 0.6
    # Nicht überschriebene Sektionen bleiben erhalten
    assert len(nxt.ukv_buckets.get("buckets")) == 2


def test_inventory_offset_list_form_multiple_buckets(tmp_path):
    """Getrennte HK-Blöcke brauchen je Bucket einen eigenen Aktivierungsabzug
    (MFG: Produkt-Bestände vs. Aufträge in Arbeit)."""
    base = _tenant_with_ukv(
        inventory_offset=[
            {"bucket": "pexCOGS", "positions": ["bv"]},
            {"bucket": "pexOPS", "positions": ["bv2"]},
        ]
    )
    base["guv_positions"].append(
        {
            "id": "bv2",
            "name": "Bestandsveränderung Leistungen",
            "category": "inventory_change",
            "accounts": ["8970"],
            "sign": "credit",
        }
    )
    off = _load_variant(_write(tmp_path, base), "").inventory_offset()
    assert [e["bucket"] for e in off] == ["pexCOGS", "pexOPS"]


def test_inventory_offset_same_position_twice_rejected(tmp_path):
    """Dieselbe Position in zwei Buckets würde sie doppelt aktivieren."""
    p = _write(
        tmp_path,
        _tenant_with_ukv(
            inventory_offset=[
                {"bucket": "pexCOGS", "positions": ["bv"]},
                {"bucket": "pexOPS", "positions": ["bv"]},
            ]
        ),
    )
    with pytest.raises(TenantConfigError, match="mehreren Buckets"):
        _load_variant(p, "")


# ─── standard_costing (Normalzuschläge) ─────────────────────────────────


def _tenant_with_stdcost(**over) -> dict:
    sc = {
        "bucket": "pexCOGS",
        "variance_bucket": "pexOPS",
        "base_position": "material",
        "base_share": 0.9,
        "surcharges": [{"id": "mgk", "label": "MGK", "rate": 0.141}],
    }
    sc.update(over)
    return _tenant_with_ukv(standard_costing=sc)


def test_standard_costing_accepted(tmp_path):
    cfg = _load_variant(_write(tmp_path, _tenant_with_stdcost()), "")
    blocks = cfg.standard_costing()
    assert len(blocks) == 1
    assert blocks[0]["bucket"] == "pexCOGS" and blocks[0]["surcharges"][0]["rate"] == 0.141
    assert blocks[0]["id"], "Block braucht eine id für die Row-Key-Namensräume"


def test_standard_costing_same_bucket_rejected(tmp_path):
    """Verrechnung und Entlastung im selben Block heben sich auf — dann zeigt
    der Block weder Normalkosten noch Abweichung."""
    p = _write(tmp_path, _tenant_with_stdcost(variance_bucket="pexCOGS"))
    with pytest.raises(TenantConfigError, match="verschieden"):
        _load_variant(p, "")


def test_standard_costing_unknown_base_position_rejected(tmp_path):
    p = _write(tmp_path, _tenant_with_stdcost(base_position="gibtsnicht"))
    with pytest.raises(TenantConfigError, match="base_position"):
        _load_variant(p, "")


@pytest.mark.parametrize("share", [0, -0.5, 1.5])
def test_standard_costing_base_share_range(tmp_path, share):
    p = _write(tmp_path, _tenant_with_stdcost(base_share=share))
    with pytest.raises(TenantConfigError, match="base_share"):
        _load_variant(p, "")


def test_standard_costing_duplicate_surcharge_id_rejected(tmp_path):
    p = _write(
        tmp_path,
        _tenant_with_stdcost(surcharges=[{"id": "mgk", "rate": 0.1}, {"id": "mgk", "rate": 0.2}]),
    )
    with pytest.raises(TenantConfigError, match="doppelt"):
        _load_variant(p, "")


def test_inventory_offset_hidden_flag_survives(tmp_path):
    """`hidden` steuert nur die Darstellung — der Betrag bleibt in der Summe."""
    p = _write(
        tmp_path,
        _tenant_with_ukv(
            inventory_offset=[{"bucket": "pexCOGS", "positions": ["bv"], "hidden": True}]
        ),
    )
    assert _load_variant(p, "").inventory_offset()[0]["hidden"] is True


def test_standard_costing_base_key_revtype(tmp_path):
    """Umsatz als Bemessungsgrundlage: der Row-Key einer Umsatzart."""
    base = _tenant_with_stdcost(base_key="revtype_prod", base_position=None)
    base.pop("revenue_types", None)
    base["revenue_types"] = [{"id": "prod", "label": "P", "accounts": ["8400"]}]
    del base["ukv_buckets"]["standard_costing"]["base_position"]
    cfg = _load_variant(_write(tmp_path, base), "")
    assert cfg.standard_costing()[0]["base_key"] == "revtype_prod"


def test_standard_costing_unknown_base_key_rejected(tmp_path):
    base = _tenant_with_stdcost(base_key="revtype_gibtsnicht")
    del base["ukv_buckets"]["standard_costing"]["base_position"]
    with pytest.raises(TenantConfigError, match="base_key"):
        _load_variant(_write(tmp_path, base), "")


def test_standard_costing_base_key_and_position_conflict(tmp_path):
    p = _write(tmp_path, _tenant_with_stdcost(base_key="material"))
    with pytest.raises(TenantConfigError, match="schließen sich aus"):
        _load_variant(p, "")


def test_standard_costing_forward_reference_rejected(tmp_path):
    """`of` darf nur auf einen VORHER definierten Satz zeigen — sonst wird
    sequenziell gegen 0 gerechnet und die Kalkulation ist still falsch."""
    p = _write(
        tmp_path,
        _tenant_with_stdcost(
            surcharges=[
                {"id": "mgk", "rate": 0.1, "of": "mek"},
                {"id": "mek", "rate": 0.3},
            ]
        ),
    )
    with pytest.raises(TenantConfigError, match="vorher definierter"):
        _load_variant(p, "")


def test_standard_costing_cascade_accepted(tmp_path):
    p = _write(
        tmp_path,
        _tenant_with_stdcost(
            surcharges=[
                {"id": "mek", "rate": 0.2655},
                {"id": "mgk", "rate": 0.1738, "of": "mek"},
            ]
        ),
    )
    sc = _load_variant(p, "").standard_costing()[0]
    assert sc["surcharges"][1]["of"] == "mek"


def test_standard_costing_multiple_blocks(tmp_path):
    """Getrennte COGS-Blöcke brauchen je einen eigenen Satz-Katalog
    (MFG: Products und Services mit unterschiedlichen Quoten)."""
    base = _tenant_with_ukv(
        standard_costing=[
            {
                "id": "prod",
                "bucket": "pexCOGS",
                "variance_bucket": "pexOPS",
                "base_position": "material",
                "surcharges": [{"id": "mek", "rate": 0.25}],
            },
            {
                "id": "serv",
                "bucket": "pexOPS",
                "variance_bucket": "pexCOGS",
                "base_position": "material",
                "surcharges": [{"id": "hek", "rate": 0.6}],
            },
        ]
    )
    blocks = _load_variant(_write(tmp_path, base), "").standard_costing()
    assert [b["id"] for b in blocks] == ["prod", "serv"]


def test_standard_costing_same_bucket_twice_rejected(tmp_path):
    """Zwei Kataloge auf denselben Block würden die COGS doppelt rechnen."""
    base = _tenant_with_ukv(
        standard_costing=[
            {
                "bucket": "pexCOGS",
                "variance_bucket": "pexOPS",
                "base_position": "material",
                "surcharges": [{"id": "mek", "rate": 0.25}],
            },
            {
                "bucket": "pexCOGS",
                "variance_bucket": "pexOPS",
                "base_position": "material",
                "surcharges": [{"id": "hek", "rate": 0.6}],
            },
        ]
    )
    with pytest.raises(TenantConfigError, match="mehrfach kalkuliert"):
        _load_variant(_write(tmp_path, base), "")


# ─── Gestaffelte Zwischensummen (Deckungsbeitragsrechnung) ──────────────


def test_bucket_subtotal_accepted(tmp_path):
    base = _tenant_with_ukv()
    base["ukv_buckets"]["buckets"] = [
        {
            "id": "pexCOGS",
            "label": "Variable Kosten",
            "subtotal": "Deckungsbeitrag I",
            "subtotal_margin": "DB I in % vom Umsatz",
        },
        {"id": "pexOPS", "label": "Fixkosten"},
    ]
    buckets = _load_variant(_write(tmp_path, base), "").ukv_buckets["buckets"]
    assert buckets[0]["subtotal"] == "Deckungsbeitrag I"


def test_bucket_subtotal_margin_without_subtotal_rejected(tmp_path):
    """Die Prozentzeile bezieht sich auf die Zwischensumme — ohne die ist sie
    sinnlos und wuerde still verschluckt."""
    base = _tenant_with_ukv()
    base["ukv_buckets"]["buckets"] = [
        {"id": "pexCOGS", "label": "X", "subtotal_margin": "DB I %"},
        {"id": "pexOPS", "label": "Y"},
    ]
    with pytest.raises(TenantConfigError, match="subtotal_margin ohne subtotal"):
        _load_variant(_write(tmp_path, base), "")


def test_bucket_subtotal_must_be_string(tmp_path):
    base = _tenant_with_ukv()
    base["ukv_buckets"]["buckets"] = [
        {"id": "pexCOGS", "label": "X", "subtotal": True},
        {"id": "pexOPS", "label": "Y"},
    ]
    with pytest.raises(TenantConfigError, match="muss ein String sein"):
        _load_variant(_write(tmp_path, base), "")


def test_admin_save_without_ukv_keeps_gkv_tenant_buildable(tmp_path, monkeypatch):
    """Ein Admin-Save ohne UKV-Angaben darf einem Mandanten ohne ukv_buckets
    keinen leeren UKV-Block unterschieben (sonst: „buckets ist leer“)."""
    import json
    import shutil

    from pipeline import tenant_config as tc

    examples = Path(__file__).resolve().parent.parent / "examples"
    shutil.copytree(examples / "demo-gmbh", tmp_path / "demo-gmbh")
    (tmp_path / "demo-gmbh" / "reporting_overrides.json").write_text(
        json.dumps({"features": {"forecast": True}, "_meta": {"savedBy": "t"}})
    )
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    monkeypatch.setenv("REPORTING_TENANTS_LAYOUT", "flat")
    raw = json.loads((tmp_path / "demo-gmbh" / "tenant.json").read_text())
    assert "ukv_buckets" not in raw
    tc._apply_overrides(raw, "demo-gmbh")
    assert "ukv_buckets" not in raw
