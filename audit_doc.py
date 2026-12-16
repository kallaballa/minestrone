#!/usr/bin/env python3
"""soup++ design-document audit harness.

Checks the design document against the executable spec mechanically:
  1. Appendix A verbatim equality with live --report output
  2. Appendix B structural invariants (keyset column constant, DOM numbers)
  3. Section 7.1 benchmark table equals the Appendix B reference run
  4. Test-count claims (header, 13.1) and Appendix C census vs live census
  5. Cross-references (N) / (N.M) resolve to real headings
  6. Em/en-dash absence
  7. Headline figures (traffic, storage, cost, export, DOM, chain ms) vs model
  8. Cost breakdowns in 11.2 sum exactly to their totals
  9. Mutation gate: Appendix G lists exactly the spec's MUTANTS; live gate 13/13
 10. Stale figures (old totals, old test count) confined to Appendix G
 11. Semantic pins (backup design is 10.1, chain ms 0.016, email cases count,
     heavy-user page count, slug CHECK, interval floor, import report, mirror)
 12. Coverage claim in Appendix H matches measured coverage

Run: python3 audit_doc.py [--skip-mutants] [--skip-coverage]
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import unittest
from collections import Counter

sys.path.insert(0, ".")
import soup_pp_spec as spec  # noqa: E402

DOC = "design.md"
FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}" + (f" -- {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def main() -> int:
    skip_mutants = "--skip-mutants" in sys.argv
    skip_coverage = "--skip-coverage" in sys.argv
    doc = open(DOC, encoding="utf-8").read()

    # ---- 1. Appendix A verbatim ----
    m = re.search(r"### Appendix A:.*?```text\n(.*?)```", doc, re.DOTALL)
    appendix_a = m.group(1) if m else None
    live_report = spec.report() + "\n"
    check("Appendix A verbatim == live --report",
          appendix_a is not None and appendix_a == live_report,
          "appendix differs from live report output")

    # ---- 2. Appendix B structural invariants ----
    m = re.search(r"### Appendix B:.*?```text\n(.*?)```", doc, re.DOTALL)
    appb = m.group(1) if m else ""
    check("Appendix B exists", bool(appb))
    check("Appendix B: pagination header",
          "deep pagination, page size 20, 200000 rows" in appb)
    rows = re.findall(r"^\s*(\d+)\s+([\d.]+)\s+([\d.]+)\s*$", appb, re.M)
    depths = {r[0]: (float(r[1]), float(r[2])) for r in rows}
    check("Appendix B: depths 0/1000/5000/9900",
          set(depths) == {"0", "1000", "5000", "9900"}, str(sorted(depths)))
    keyset_vals = {v[1] for v in depths.values()}
    check("Appendix B: keyset column constant across depths",
          len(keyset_vals) == 1, str(keyset_vals))
    check("Appendix B: OFFSET degrades with depth",
          depths["0"][0] < depths["1000"][0] < depths["5000"][0] < depths["9900"][0])
    check("Appendix B: DOM 645,030", "645,030 DOM nodes" in appb)
    check("Appendix B: DOM window 1,800 (0.28%)", "1,800 DOM nodes (0.28%)" in appb)
    check("Appendix B: chain depth 20, 21 posts",
          "repost-chain CTE, depth 20" in appb and "21 posts traversed" in appb)

    # ---- 3. Section 7.1 table == Appendix B reference run ----
    m71 = re.search(r"### 7\.1.*?\| Depth \(pages\) \| OFFSET \(ms\) \| Keyset \(ms\) \|\n\|---\|---\|---\|\n(.*?)\n\n", doc, re.DOTALL)
    ok71 = False
    detail71 = "7.1 benchmark table not found"
    if m71:
        rows71 = re.findall(r"\|\s*(\d[\d,]*)\s*\|\s*([\d.]+)\s*\|\s*([\d.]+)\s*\|", m71.group(1))
        t71 = {r[0].replace(",", ""): (r[1], r[2]) for r in rows71}
        ok71 = set(t71) == set(depths) and all(
            t71[d] == (f"{depths[d][0]:.3f}", f"{depths[d][1]:.3f}") for d in depths)
        detail71 = f"7.1 table {t71} != Appendix B {depths}"
    check("7.1 benchmark table == Appendix B reference run", ok71, detail71)

    # ---- 4. Test census ----
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(spec)
    census: Counter[str] = Counter()

    def walk(su):
        for t in su:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                census[t.__class__.__name__] += 1
    walk(suite)
    total = sum(census.values())

    claimed_header = re.search(r"an? (\d+)-test verification suite", doc)
    check("header test count == live census",
          claimed_header is not None and int(claimed_header.group(1)) == total,
          f"doc says {claimed_header.group(1) if claimed_header else '?'} vs {total}")
    m12 = re.search(r"\| Tests \| `python3 soup_pp_spec.py` \| (\d+) unit", doc)
    check("1.2 test count == live census",
          m12 is not None and int(m12.group(1)) == total,
          f"1.2 says {m12.group(1) if m12 else '?'} vs {total}")
    m131 = re.search(r"\*\*Executable spec \((\d+) tests", doc)
    check("13.1 test count == live census",
          m131 is not None and int(m131.group(1)) == total,
          f"13.1 says {m131.group(1) if m131 else '?'} vs {total}")

    mC = re.search(r"### Appendix C:.*?\n\n(.*)", doc, re.DOTALL)
    name_map = {
        "Post contracts": "PostContractTests", "email classification": "EmailClassifierTests",
        "cursor codec": "CursorTests", "feed pagination": "FeedPaginationTests",
        "attribution": "AttributionTests", "privacy": "PrivacyTests",
        "windowing": "WindowingTests", "tag parsing": "TagParsingTests",
        "API examples": "ApiExampleTests", "traffic": "TrafficModelTests",
        "storage/cost": "StorageCostTests", "export": "ExportTests",
        "DDL": "DDLTests", "SQLite integration": "SQLiteIntegrationTests",
        "downsouper import": "DownsouperImportTests", "audit hardening": "AuditHardeningTests",
        "report data": "ReportDataTests",
    }
    ok_c, detail_c = True, ""
    if mC:
        inv = re.findall(r"([A-Za-z/ ]+?) \((\d+)\)", mC.group(1))
        doc_census = {}
        for label, n in inv:
            label = label.strip()
            if label in name_map:
                doc_census[name_map[label]] = int(n)
        ok_c = doc_census == dict(census)
        detail_c = f"Appendix C {doc_census} vs live {dict(census)}"
    check("Appendix C census == live census", ok_c, detail_c)

    mCtitle = re.search(r"### Appendix C: Spec test inventory \((\d+) tests", doc)
    check("Appendix C title count == live census",
          mCtitle is not None and int(mCtitle.group(1)) == total)

    # ---- 5. Cross-references ----
    body = doc[:doc.find("## 18. Appendices")] if "## 18. Appendices" in doc else doc
    headings = set(re.findall(r"^#{2,3} (\d+(?:\.\d+)?)", doc, re.M))
    refs = re.findall(r"\(([\d]+(?:\.\d+)?(?:\s*,\s*\d+(?:\.\d+)?)*)\)", body)
    bad_refs = set()
    for r in refs:
        for part in r.split(","):
            part = part.strip()
            if part and re.fullmatch(r"\d{1,2}(\.\d{1,2})?", part) and part not in headings:
                bad_refs.add(part)
    check("cross-references resolve to headings", not bad_refs,
          f"dangling: {sorted(bad_refs)}")

    # ---- 6. Dash hygiene ----
    check("no em/en dashes in doc", "\u2014" not in doc and "\u2013" not in doc)

    # ---- 7. Headline figures vs model (single source: report_data) ----
    data = spec.report_data()
    cost_rows = {row["key"]: row for row in data["cost"]}
    m112 = re.search(r"### 11\.2.*?\n(.*?)\n\n\*\*Reading", doc, re.DOTALL)
    region_112 = m112.group(1) if m112 else ""
    for key, label in (("year-1", "year-1"), ("soup-peak", "soup peak"),
                       ("stress-250k", "stress")):
        c = cost_rows[key]
        total_s = f"{c['total_eur']:.2f}"
        check(f"doc cites computed total {label} ({total_s})",
              f"**{total_s}**" in doc,
              f"bold total {total_s} missing from the 11.2 table")
    check("doc cites EUR/user figures inside 11.2",
          all(f"{cost_rows[k]['eur_per_user_month']}" in region_112
              for k in ("year-1", "soup-peak", "stress-250k")))
    check("doc cites vs-soup-2020 pct inside 11.2",
          all(f"{cost_rows[k]['vs_soup_2020_pct']}%" in region_112
              for k in ("year-1", "soup-peak", "stress-250k")))
    for row in data["storage"]:
        check(f"doc cites storage posts for {row['users']} users ({row['total_posts']})",
              f"{row['total_posts']:,}" in doc)
        check(f"doc cites storage media for {row['users']} users ({row['media_gb']})",
              f"{row['media_gb']}" in doc)
        check(f"doc cites storage db for {row['users']} users ({row['db_gb']})",
              f"{row['db_gb']}" in doc)
    check("doc cites upload limit 10,485,760 bytes",
          "10,485,760 bytes" in doc)
    check("doc cites DOM 645,030 (table row or appendix)",
          re.search(r"\|\s*645,030\s*\||645,030 DOM nodes", doc) is not None)
    check("doc cites DOM window 1,800 (0.28%) (table row or appendix)",
          re.search(r"1,800 DOM nodes \(0\.28%\)|\|\s*1,800 \(0\.28%\)\s*\|", doc) is not None)
    check("doc cites export 7.60 GiB in 2.6 minutes",
          "7.60 GiB in 2.6 minutes" in doc)
    appg_pos = doc.find("### Appendix G:")
    normative = doc[:appg_pos] if appg_pos >= 0 else doc
    chain_ms = set(re.findall(r"0\.01\d ms", normative))
    check("chain ms figure consistent everywhere (0.016 ms)",
          chain_ms == {"0.016 ms"}, str(chain_ms))
    check("doc heavy-user page count is 1,076 (21,501 posts / 20)",
          "1,076-page" in doc and "2,151-page" not in doc)
    m73 = re.search(r"EmailClassifierTests`?, (\d+) cases", doc)
    check("7.3 email case count == live",
          m73 is not None and int(m73.group(1)) == census["EmailClassifierTests"],
          f"doc says {m73.group(1) if m73 else '?'} vs {census['EmailClassifierTests']}")

    # ---- 8. Cost breakdown sums ----
    ok_sum, detail_sum = True, ""
    if m112:
        rows112 = re.findall(r"\|[^|]+\|\s*\*{0,2}(\d+\.\d+)\*{0,2}\s*\|([^|]+)\|[^|]+\|[^|]+\|", region_112)
        if len(rows112) != 3:
            ok_sum, detail_sum = False, f"expected 3 cost rows, got {len(rows112)}"
        for total_s, breakdown in rows112:
            nums = [float(x) for x in re.findall(r"(\d+\.\d\d?)", breakdown)]
            if not nums or abs(sum(nums) - float(total_s)) > 0.005:
                ok_sum = False
                detail_sum += f"row {total_s}: components {nums} sum {sum(nums):.2f}; "
    else:
        ok_sum, detail_sum = False, "11.2 table not found"
    check("11.2 breakdowns sum exactly to totals", ok_sum, detail_sum)

    # ---- 9. Mutation gate ----
    mutant_ids = [m["id"] for m in spec.MUTANTS]
    check("spec defines exactly 13 mutants", len(mutant_ids) == 13, str(mutant_ids))
    g = doc.split("### Appendix G:")[1].split("### Appendix")[0] if "### Appendix G:" in doc else ""
    listed = re.findall(r"\| (M\d+) \| ([^|]+)\|", g)
    listed_map = {mid: name.strip() for mid, name in listed}
    check("Appendix G lists all mutants with matching names",
          set(listed_map) == set(mutant_ids)
          and all(listed_map[m["id"]] == m["name"] for m in spec.MUTANTS if m["id"] in listed_map),
          f"doc {sorted(listed_map)} vs spec {sorted(mutant_ids)}")
    check("doc claims 13/13 mutation gate near the word gate",
          re.search(r"gate[^.;]{0,120}13/13|13/13[^.;]{0,120}gate", doc) is not None)
    if not skip_mutants:
        proc = subprocess.run([sys.executable, "soup_pp_spec.py", "--mutants"],
                              capture_output=True, text=True, timeout=600)
        out = proc.stdout
        check("live mutation gate kills 13/13",
              proc.returncode == 0 and "13/13 killed" in out and "SURVIVED" not in out,
              out[-500:])

    # ---- 10. Stale figures confined to Appendix G ----
    appg_start = doc.find("### Appendix G:")
    outside_g = doc[:appg_start] if appg_start >= 0 else doc
    for stale in ("29.08", "164.80", "476.61"):
        check(f"stale total {stale} only in Appendix G", stale not in outside_g)
    check("stale test count 83 only in Appendix G",
          not re.search(r"(?<![\d.])83(?![\d.])", outside_g))
    check("doc has Appendix H (v1.2 audit)", "### Appendix H:" in doc)
    check("doc version is 1.2", "Version 1.2" in doc)

    # ---- 11. Semantic pins ----
    check("backup design referenced as 10.1, not 10.2",
          "backup design (10.1)" in doc and "backup design (10.2)" not in doc
          and "backup target (10.1)" in doc and "backup target (10.2)" not in doc)
    check("doc mentions --mutants mode", "--mutants" in doc)
    check("doc pins slug length CHECK",
          "1-35" in doc and "soups_slug_length" in spec.POSTGRES_DDL)
    check("doc pins interval floor 15 min (patron), 60 free",
          "interval_min >= 15" in spec.POSTGRES_DDL and "15-min" in doc)
    check("spec has import_downsouper_report and doc cites it",
          hasattr(spec, "import_downsouper_report") and "import_downsouper_report" in doc)
    check("doc cites second-provider backup pricing",
          "second-provider box" in doc or "second-provider" in doc)
    check("mirror covers all canonical tables",
          set(spec.parse_ddl(spec.SQLITE_SCHEMA)) == set(spec.parse_ddl(spec.POSTGRES_DDL)),
          f"mirror {sorted(spec.parse_ddl(spec.SQLITE_SCHEMA))}")
    check("doc no longer claims 'R2 storage class'", "R2 storage class" not in outside_g)
    check("doc budget claim matches model (no 'four-figure annual budget')",
          "four-figure annual budget" not in outside_g)

    # ---- 12b. CLI dispatch via subprocess ----
    check_cli_modes(doc)

    # ---- 12. Coverage claim ----
    if not skip_coverage:
        pct, denom = measure_coverage()
        h_section = doc.split("### Appendix H:")[1] if "### Appendix H:" in doc else ""
        mH = re.search(r"Coverage: (\d+\.\d)% of (\d+) AST", h_section)
        check("Appendix H coverage matches measured",
              mH is not None and mH.group(1) == f"{pct:.1f}" and mH.group(2) == str(denom),
              f"doc says {mH.groups() if mH else '?'} vs measured {pct:.1f}% of {denom}")

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


def _executable_lines(tree: ast.Module) -> set[int]:
    """AST-executable lines: first line of every statement, docstrings and
    bare-string statements excluded."""
    lines: set[int] = set()

    def is_bare_string(stmt):
        return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str))

    def visit_body(body):
        for stmt in body:
            if is_bare_string(stmt):
                continue
            lines.add(stmt.lineno)
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit_body(stmt.body)
                continue
            for attr in ("body", "orelse", "finalbody"):
                sub = getattr(stmt, attr, None)
                if sub:
                    visit_body(sub)
            for h in getattr(stmt, "handlers", []) or []:
                lines.add(h.lineno)
                visit_body(h.body)

    visit_body(tree.body)
    return lines


def measure_coverage():
    """Run the suite under a sys.settrace line tracer.

    Returns (pct, denominator) over AST-executable lines (first-line-of-
    statement denominator, docstrings and bare-string statements excluded).
    """
    code = (
        "import sys, unittest\n"
        "sys.path.insert(0, '.')\n"
        "hit = set()\n"
        "def tracer(frame, event, arg):\n"
        "    if event == 'line' and frame.f_code.co_filename.endswith('soup_pp_spec.py'):\n"
        "        hit.add(frame.f_lineno)\n"
        "    return tracer\n"
        "sys.settrace(tracer)\n"
        "import soup_pp_spec\n"
        "unittest.main(module='soup_pp_spec', argv=['x'], exit=False)\n"
        "sys.settrace(None)\n"
        "print(sorted(hit))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-500:])
    hit = set(eval(proc.stdout.strip().splitlines()[-1]))
    tree = ast.parse(open("soup_pp_spec.py", encoding="utf-8").read())
    executable = _executable_lines(tree)
    covered = len(hit & executable)
    return 100.0 * covered / len(executable), len(executable)


def check_cli_modes(doc):
    """CLI dispatch is exercised via subprocess (not importable in-suite)."""
    proc = subprocess.run([sys.executable, "soup_pp_spec.py", "--report"],
                           capture_output=True, text=True, timeout=120)
    check("CLI --report prints the model tables",
          proc.returncode == 0 and proc.stdout == spec.report() + "\n")
    proc = subprocess.run([sys.executable, "soup_pp_spec.py", "--json"],
                          capture_output=True, text=True, timeout=120)
    check("CLI --json emits the structured model",
          proc.returncode == 0 and json.loads(proc.stdout) == spec.report_data(),
          proc.stderr[-300:])
    proc = subprocess.run([sys.executable, "soup_pp_spec.py", "--bench"],
                           capture_output=True, text=True, timeout=300)
    b = proc.stdout
    check("CLI --bench prints benchmark invariants",
          proc.returncode == 0 and "645,030 DOM nodes" in b
          and "1,800 DOM nodes (0.28%)" in b and "21 posts traversed" in b)


if __name__ == "__main__":
    raise SystemExit(main())