"""ukv_splits.py
----------------
Reine Arithmetik für die beiden UKV-Split-Primitiven:

* ``ukv_buckets.position_splits``   — eine GuV-Position gewichtet auf mehrere
  UKV-Buckets aufteilen, plus optional fixe Beträge je Bucket.
* ``ukv_buckets.cost_center_splits`` — die Personalkosten *einer Kostenstelle*
  gewichtet auf mehrere Buckets aufteilen.

Ausgelagert aus ``build_dashboard`` (das beim Import einen Tenant lädt), damit
die Split-Logik ohne Tenant-Kontext unit-testbar ist.

Beispiele:
  * Raumkosten nach Flächenschlüssel auf OPS/PRD/GAD/SAL, Parkplatzmiete
    475 €/M fix auf GAD.
  * Kostenstelle PRD zu ~26 % in die Herstellungskosten, Rest bleibt F&E —
    weil die Personio-Abteilung („Development") nicht deckungsgleich ist mit
    der Funktion im Sinne von § 255 Abs. 2 HGB.

Beide Verfahren teilen dieselbe Arithmetik: der Bucket mit dem größten Anteil
absorbiert den Rundungsrest, damit Σ der Teile centgenau dem Ausgangswert
entspricht. Das ist die Voraussetzung dafür, dass GKV- und UKV-Ansicht
aufeinander abstimmen (siehe ``validate_gkv_ukv_consistency``).
"""

from __future__ import annotations


def split_key(pos_id: str, bucket_id: str) -> str:
    """Synthetischer Row-/UKV-Key für einen Bucket-Anteil einer gesplitteten Position."""
    return f"{pos_id}__{bucket_id}"


def cost_center_key(ks_id: str, bucket_id: str) -> str:
    """Row-Key für den Bucket-Anteil einer gesplitteten Kostenstelle.

    Ungesplittete Kostenstellen behalten ``personal_<ks>`` — der Renderer
    entscheidet anhand des Split-Mappings, welchen Key er liest.
    """
    return f"personal_{ks_id}__{bucket_id}"


def distribute(value: float, shares: dict, fixed: dict | None = None) -> dict:
    """Verteilt ``value`` gemäß ``shares`` (Σ ≈ 1) auf die Keys, plus ``fixed``.

    ``base = value − Σ fixed``; der Bucket mit dem größten Anteil bekommt den
    Rundungsrest, sodass Σ des Ergebnisses centgenau ``value`` ist (die shares
    summieren sich auf 5 Nachkommastellen nicht exakt zu 1,0).

    Gibt ``{}`` zurück, wenn keine shares definiert sind.
    """
    if not shares:
        return {}
    fixed = fixed or {}
    base = value - sum(fixed.values())
    plug = max(shares, key=lambda b: shares[b])
    assigned = 0.0
    part: dict = {}
    for bkt, share in shares.items():
        if bkt != plug:
            p = round(base * share, 2)
            part[bkt] = p
            assigned += p
    part[plug] = round(base - assigned, 2)
    return {bkt: round(part[bkt] + (fixed.get(bkt) or 0.0), 2) for bkt in shares}


def apply_cost_center_split(row: dict, split: dict, has_plan: bool) -> dict:
    """Materialisiert die Bucket-Aufteilung einer Kostenstelle in ``row``.

    Liest ``row['<prefix>personal_<ks>']`` und schreibt je Bucket
    ``row['<prefix>personal_<ks>__<bucket>']`` für Ist und – falls ``has_plan``
    – Plan. Der ungesplittete Parent-Key bleibt erhalten (die GKV-Ansicht und
    der Konsistenz-Check rechnen weiter mit ihm).
    """
    ks = split["cost_center"]
    shares = split.get("shares") or {}
    if not shares:
        return row
    for prefix in ("", "plan_"):
        if prefix == "plan_" and not has_plan:
            continue
        val = row.get(f"{prefix}personal_{ks}", 0.0) or 0.0
        for bkt, amt in distribute(val, shares).items():
            row[f"{prefix}{cost_center_key(ks, bkt)}"] = amt
    return row


def apply_position_split(row: dict, split: dict, has_plan: bool) -> dict:
    """Materialisiert die gewichtete Bucket-Aufteilung einer Position in ``row``.

    Für Ist (Präfix "") und – falls ``has_plan`` – Plan ("plan_"): liest den
    Parent-Wert ``row[<prefix><position>]``, zieht die fixen Beträge ab
    (``base = value − Σ fixed_eur``), verteilt ``base`` gemäß ``shares`` auf die
    Buckets und addiert die fixen Beträge wieder auf. Der Bucket mit dem größten
    Anteil absorbiert den Rundungsrest, sodass Σ der Bucket-Anteile centgenau ==
    Parent-Position ist (shares summieren sich auf 5 Stellen nicht exakt zu 1,0).

    Schreibt je Bucket ``row[<prefix><position>__<bucket>]`` und gibt ``row`` zurück.
    """
    pos = split["position"]
    fixed = split.get("fixed_eur") or {}
    shares = split.get("shares") or {}
    if not shares:
        return row
    for prefix in ("", "plan_"):
        if prefix == "plan_" and not has_plan:
            continue
        val = row.get(f"{prefix}{pos}", 0.0) or 0.0
        for bkt, amt in distribute(val, shares, fixed).items():
            row[f"{prefix}{split_key(pos, bkt)}"] = amt
    return row
