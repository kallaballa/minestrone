#!/usr/bin/env python3
"""soup++ document generator: renders the computed regions of design.md
from the executable spec, so they cannot drift.

Regions are delimited by HTML comment markers on their own lines:

    <!-- soup-gen: region-id -->
    ...generated content...
    <!-- /soup-gen -->

Known regions (each rendered from the live spec, never hand-edited):

    cost-table         the 11.2 monthly-cost table, from report_data()
    appendix-a         the Appendix A code block, from report()
    appendix-c-census  the Appendix C per-class test census, from the
                       live unittest census and CLASS_LABELS
    mutant-table       the Appendix G mutant table, from MUTANTS

Rules:
  - A missing marker, an unknown region id, an empty render, or a test
    class without a census label raises: a missing slot must fail loudly,
    never render empty (the failure class of audit findings S1/S4/H14).
  - `python3 generate_doc.py` rewrites design.md in place.
  - `python3 generate_doc.py --check` regenerates in memory and exits 1
    if the committed document drifted; gates.sh runs this as a gate.
"""

from __future__ import annotations

import sys
import unittest
from collections import Counter

sys.path.insert(0, ".")
import soup_pp_spec as spec  # noqa: E402

DOC = "design.md"

# Ordered mapping of the human-readable Appendix C label to the unittest
# class. Shared with audit_doc.py: one mapping, two consumers.
CLASS_LABELS: dict[str, str] = {
    "Post contracts": "PostContractTests",
    "email classification": "EmailClassifierTests",
    "cursor codec": "CursorTests",
    "feed pagination": "FeedPaginationTests",
    "attribution": "AttributionTests",
    "privacy": "PrivacyTests",
    "windowing": "WindowingTests",
    "tag parsing": "TagParsingTests",
    "API examples": "ApiExampleTests",
    "traffic": "TrafficModelTests",
    "storage/cost": "StorageCostTests",
    "export": "ExportTests",
    "DDL": "DDLTests",
    "SQLite integration": "SQLiteIntegrationTests",
    "downsouper import": "DownsouperImportTests",
    "audit hardening": "AuditHardeningTests",
    "report data": "ReportDataTests",
}

COST_SCENARIO_LABELS = {
    "year-1": "year-1 (10k)",
    "soup-peak": "soup peak (70k)",
    "stress-250k": "stress (250k)",
}


def live_census() -> Counter:
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(spec)
    census: Counter = Counter()

    def walk(su):
        for t in su:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                census[t.__class__.__name__] += 1
    walk(suite)
    return census


def render_cost_table() -> str:
    lines = [
        "| Scenario | Total | Breakdown | EUR/user/mo | vs soup 2020 |",
        "|---|---|---|---|---|",
    ]
    for row in spec.report_data()["cost"]:
        if row["key"] not in COST_SCENARIO_LABELS:
            raise ValueError(f"cost row {row['key']!r} has no document label")
        app_db = (f"app+db {row['app_vm_eur'] + row['db_vm_eur']:.2f}"
                  if row["db_vm_eur"] else f"app {row['app_vm_eur']:.2f}")
        breakdown = (f"{app_db}, backups {row['hetzner_backups_eur']:.2f}, "
                     f"R2 {row['r2_total_eur']:.2f}, box {row['storage_box_eur']:.2f}, "
                     f"second-provider box {row['second_provider_box_eur']:.2f}, "
                     f"domain {row['domain_eur']:.2f}")
        lines.append(f"| {COST_SCENARIO_LABELS[row['key']]} | **{row['total_eur']:.2f}** "
                     f"| {breakdown} | {row['eur_per_user_month']} "
                     f"| {row['vs_soup_2020_pct']}% |")
    return "\n".join(lines)


def render_appendix_a() -> str:
    return "```text\n" + spec.report() + "\n```"


def render_census() -> str:
    census = live_census()
    labeled = set(CLASS_LABELS.values())
    if labeled != set(census):
        raise ValueError(f"census and labels diverge: "
                         f"unlabeled classes {sorted(set(census) - labeled)}, "
                         f"stale labels {sorted(labeled - set(census))}")
    parts = [f"{label} ({census[cls]})" for label, cls in CLASS_LABELS.items()]
    return ", ".join(parts) + "."


def render_mutant_table() -> str:
    lines = [
        "| Mutant | Name | Simulated regression |",
        "|---|---|---|",
    ]
    for m in spec.MUTANTS:
        lines.append(f"| {m['id']} | {m['name']} | {m['description']} |")
    return "\n".join(lines)


REGION_RENDERERS = {
    "cost-table": render_cost_table,
    "appendix-a": render_appendix_a,
    "appendix-c-census": render_census,
    "mutant-table": render_mutant_table,
}


def generate(doc: str) -> str:
    for region, render in REGION_RENDERERS.items():
        start = f"<!-- soup-gen: {region} -->"
        end = "<!-- /soup-gen -->"
        if doc.count(start) != 1:
            raise ValueError(f"region {region!r}: start marker "
                             f"found {doc.count(start)} times, expected 1")
        i = doc.index(start) + len(start)
        j = doc.index(end, i)
        content = render()
        if not content.strip():
            raise ValueError(f"region {region!r} rendered empty")
        doc = doc[:i] + "\n" + content + "\n" + doc[j:]
    return doc


def main() -> int:
    check = "--check" in sys.argv
    with open(DOC, encoding="utf-8") as fh:
        doc = fh.read()
    new = generate(doc)
    if new == doc:
        print("document in sync with the spec (no drift)")
        return 0
    if check:
        old_lines = doc.splitlines()
        new_lines = new.splitlines()
        print("document drift detected; run: python3 generate_doc.py")
        for k, (a, b) in enumerate(zip(old_lines, new_lines)):
            if a != b:
                print(f"  line {k + 1}: -{a!r}")
                print(f"          +{b!r}")
        if len(old_lines) != len(new_lines):
            print(f"  line count {len(old_lines)} -> {len(new_lines)}")
        return 1
    with open(DOC, "w", encoding="utf-8") as fh:
        fh.write(new)
    print("rewrote computed regions of", DOC)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
