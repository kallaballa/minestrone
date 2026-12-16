# minestrone

The soup++ rebuild: full design document plus its executable specification,
a single stdlib-only Python module whose 97-test suite verifies every
deterministic core of the design. (Working title; see design.md, risk R6.)

## Artifacts

| File | What it is |
|---|---|
| `design.md` | Full design document (v1.2, audited): product, data, algorithms, API, infrastructure, cost model, governance |
| `soup_pp_spec.py` | Executable specification: every deterministic core plus the verification suite, benchmarks, cost model, canonical DDL, downsouper importer, mutation gate |
| `audit_doc.py` | Document audit harness: 62 mechanical checks that every figure, census, and appendix in `design.md` matches live spec output |
| `generate_doc.py` | Document generator: rewrites `design.md`'s computed regions (11.2 cost table, Appendix A, Appendix C census, Appendix G mutant table) from the spec; `--check` fails on drift |
| `gates.sh` | One command that runs all verification gates |

Requires Python 3.12 (stdlib only, no dependencies).

## Verification gates

Run everything (about 20-40 s):

```sh
./gates.sh
```

Or the individual gates:

```sh
python3 soup_pp_spec.py            # 97 spec tests (~1-5 s)
python3 soup_pp_spec.py --mutants  # mutation gate: 13 mutants, all must be killed
python3 generate_doc.py --check    # design.md computed regions in sync with the spec
python3 audit_doc.py                # document audit: design.md vs live spec output
python3 soup_pp_spec.py --report   # computed model tables (design.md Appendix A)
python3 soup_pp_spec.py --json     # the same tables as structured data (report_data)
python3 soup_pp_spec.py --bench    # design-decision benchmarks (design.md Appendix B)
```

Fast loop during development (skips the mutation gate):

```sh
SKIP_MUTANTS=1 ./gates.sh
```

All gates must be green before merge (design.md 13.4): suite OK, 13/13
mutants killed, document generator in sync, document audit ALL GREEN, model
tables reproducible.

## How the pieces fit

The cost/capacity scenarios are declared exactly once (`SCENARIOS` in the
spec). `report_data()` is the structured single source; `--report` renders
it for humans, `--json` emits it for tooling, the document generator
rewrites the computed regions of `design.md` from it, and the audit harness
recomputes every headline figure against it. Adding or changing a scenario
must be a reviewed decision that updates the document, not a silent drift.

If you edit a computed region of `design.md` by hand, `generate_doc.py
--check` (gate 3) will catch it; run `python3 generate_doc.py` to
regenerate, and only hand-edit the narrative sections.
