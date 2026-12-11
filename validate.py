"""VeriFlow v3 local validation — synthetic fixtures only, NOT dev scores.

1. Six verification gates vs defect-injection fixtures (expect 42/42).
2. Digest + BM25 lookup smoke test.
Run: python3 validate.py   (stdlib only)
"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from digest import digest_task
from lookup import build_index
from verify import verify_all

FIXTURES = os.path.join(HERE, "tests", "fixtures")
EXPECT = {
    "feeder_good": {"all": True},
    "feeder_unit_error": {"numeric_consistency": False},
    "missing_dxf": {"cad_presence": False},
    "invalid_json": {"json_validity": False, "numeric_consistency": False},
    "empty_run": {"file_completeness": False, "cad_presence": False,
                  "numeric_consistency": False},
    "unit_mixed": {"unit_consistency": False},
    "placeholder_run": {"no_hardcoded_outputs": False},
}

def main():
    n = ok = 0
    for name, expect in EXPECT.items():
        root = os.path.join(FIXTURES, name)
        spec = json.load(open(os.path.join(root, "spec.json")))
        report = verify_all(os.path.join(root, "task"),
                            os.path.join(root, "out"), spec)
        for r in report.results:
            n += 1
            wanted = expect.get(r.name, expect.get("all", True))
            ok += (r.passed == wanted)
            print(f"{name:<18} {r.name:<22} {'PASS' if r.passed else 'FAIL'}"
                  f"  {'expected' if r.passed == wanted else 'UNEXPECTED'}  {r.detail[:80]}")
    print(f"gate expectations met: {ok}/{n}")
    dig = digest_task(os.path.join(FIXTURES, "feeder_good", "task"))
    idx = build_index(dig)
    hits = idx.search("feeder schedule branch breaker NEC", k=3)
    print(f"digest: {dig.summary}")
    print(f"lookup: paragraphs={idx.n_docs} top={hits[0].path if hits else None}")
    print("NOTE: synthetic fixtures only. Real dev scores require the 29 "
          "gated PLE dev tasks + eval/run.py (see CHECKLIST.md).")
    return 0 if ok == n else 1

if __name__ == "__main__":
    sys.exit(main())
