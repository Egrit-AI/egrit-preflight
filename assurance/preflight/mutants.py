"""Mutation runner for the reader, standard library only: does each guard line actually decide something?

It parses src/egrit_preflight/contract.py and outcomes.py, makes one change at a time in memory (never on disk),
executes the mutated source into a fresh module and compares its verdicts (accept or reject, and `overall`) with
the shipped reader's over every committed fixture, a few hand-made documents and every short outcome list. This is a
differential check over that input set, not a property check: a mutant that changes any verdict is "killed"; one
that changes none "survives", which means no input in this set exercises that line both ways. It measures the
sensitivity of the input set to each guard, which is what protects the PF properties from being vacuous.

Mutations: `need(cond, ...)` becomes `need(not cond, ...)` anywhere in check_report; one comparison operator is
flipped in _invariants and in outcomes.overall; one returned outcome word in overall is replaced by the next.

Exit status is non-zero if a mutant of a headline line survives: in contract.py, hardware_verified,
signature_verified, overall agrees with the checks, jetson.gpu is REQUIRES_HARDWARE, jetson.gpu evidence is none
(#44), requires_hardware names jetson.gpu (#45), and rule 10 (an uncertainty's outcome, and the uncertainties match
the checks); in outcomes.py, FAIL over UNKNOWN over PASS. HEADLINE below holds the exact parsed guard expressions.
Rule 11's three guards (#45) overlap with rule 3: an empty checks list or a missing jetson.gpu check forces a
requires_hardware without jetson.gpu, so each guard alone mostly changes the message, and the fixture phrases in
tests/test_contract.py are what pin them. "if not checks" makes no mutant here (a unary not is not mutated), and
the "checks include jetson.gpu" comparison's mutant survives by design.

Run: python3 assurance/preflight/mutants.py
"""

import ast
import copy
import itertools
import json
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "egrit_preflight"
FIXTURES = REPO / "tests" / "fixtures" / "reports"
# Require each exact guard to match the expected number of mutable nodes.
# Comment/line movement cannot drop coverage, but changing a guard requires an explicit update.
HEADLINE = {
    "contract.py": (
        (ast.Call, 'doc.get("hardware_verified") is False', 1),
        (ast.Call, 'isinstance(prov, dict) and prov.get("signature_verified") is False', 1),
        (ast.Compare, 'doc.get("overall") in OVERALL', 1),
        (ast.Compare, 'doc["overall"] != expected_overall', 1),
        (ast.Compare, 'cid == "jetson.gpu"', 2),  # the outcome and evidence checks
        (ast.Compare, 'outcome != "REQUIRES_HARDWARE"', 1),
        (ast.Compare, 'evidence != "none"', 1),
        (ast.Compare, '"jetson.gpu" not in listed', 1),
        (ast.Call, 'u.get("outcome") in UNCERTAIN', 1),
        (ast.Call, 'len(pairs) == len(set(pairs)) and set(pairs) == expected', 1),
    ),
    "outcomes.py": (
        (ast.Compare, "FAIL in outcomes", 1),
        (ast.Return, "return FAIL", 1),
        (ast.Compare, "UNKNOWN in outcomes", 1),
        (ast.Return, "return UNKNOWN", 1),
    ),
}

FLIP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot,
        ast.IsNot: ast.Is, ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt}
NEXT_WORD = {"FAIL": "UNKNOWN", "UNKNOWN": "PASS", "PASS": "FAIL"}


def load_module(name, source):
    module = types.ModuleType(name)
    module.__file__ = str(SRC / f"{name}.py")
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def _in_function(tree, names):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in names:
            for inner in ast.walk(node):
                yield inner


def mutation_sites(filename, tree):
    """Yield (mutable node, expression or statement that identifies it)."""
    if filename == "contract.py":
        for node in _in_function(tree, {"check_report"}):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "need" and node.args:
                yield node, node.args[0]
        compare_scope = {"_invariants"}
    else:
        compare_scope = {"overall"}
    for node in _in_function(tree, compare_scope):
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in FLIP:
            yield node, node
    if filename == "outcomes.py":
        for node in _in_function(tree, {"overall"}):
            if isinstance(node, ast.Return) and isinstance(node.value, ast.Name) and node.value.id in NEXT_WORD:
                yield node, node


def headline_sites(filename, sites):
    anchors = {}
    for kind, anchor, _ in HEADLINE[filename]:
        parsed, = ast.parse(anchor).body
        syntax = parsed.value if isinstance(parsed, ast.Expr) else parsed
        anchors[(kind, ast.dump(syntax))] = anchor
    counts = {}
    result = set()
    for node, expression in sites:
        anchor = anchors.get((type(node), ast.dump(expression)))
        if anchor is not None:
            counts[anchor] = counts.get(anchor, 0) + 1
            result.add((node.lineno, node.col_offset))
    for _, anchor, expected in HEADLINE[filename]:
        found = counts.get(anchor, 0)
        if found != expected:
            raise SystemExit(f"{filename}: expected {expected} mutable sites for {anchor!r}, found {found}")
    return result


def mutants_of(filename, source):
    """Yield (description, tag, mutated_source) for every single-point mutation of this file."""
    tree = ast.parse(source)
    sites = list(mutation_sites(filename, tree))
    headline = headline_sites(filename, sites)
    for node, _ in sites:
        loc = (node.lineno, node.col_offset)
        mutated = copy.deepcopy(tree)
        changed = next(m for m, _ in mutation_sites(filename, mutated) if (m.lineno, m.col_offset) == loc)
        if isinstance(node, ast.Call):
            changed.args[0] = ast.UnaryOp(op=ast.Not(), operand=changed.args[0])
            description = f"need(not ...) at line {node.lineno}"
        elif isinstance(node, ast.Compare):
            changed.ops = [FLIP[type(node.ops[0])]()]
            description = f"flip {type(node.ops[0]).__name__} at line {node.lineno}"
        else:
            changed.value = ast.Name(id=NEXT_WORD[node.value.id], ctx=ast.Load())
            description = f"return {NEXT_WORD[node.value.id]} instead of {node.value.id} at line {node.lineno}"
        tag = "headline" if loc in headline else "other"
        yield description, tag, ast.unparse(ast.fix_missing_locations(mutated))


def handmade():
    """Documents that each break one rule the fixtures may not isolate, plus a few that obey all of them."""
    with open(FIXTURES / "valid" / "pass-observed.json", "rb") as fh:
        base = json.load(fh)
    docs = {}

    def variant(name, mutate):
        doc = copy.deepcopy(base)
        mutate(doc)
        docs[name] = doc

    variant("hardware_verified_true", lambda d: d.__setitem__("hardware_verified", True))
    variant("hardware_verified_missing", lambda d: d.pop("hardware_verified"))
    variant("signature_verified_true", lambda d: d["image"]["provenance"].__setitem__("signature_verified", True))
    variant("provenance_null", lambda d: d["image"].__setitem__("provenance", None))
    variant("gpu_pass", lambda d: d["checks"][4].__setitem__("outcome", "PASS"))
    variant("gpu_fail", lambda d: d["checks"][4].__setitem__("outcome", "FAIL"))
    variant("overall_pass_over_unknown", lambda d: d.__setitem__("overall", "PASS"))
    variant("overall_fail_over_unknown", lambda d: d.__setitem__("overall", "FAIL"))
    variant("image_null", lambda d: d.__setitem__("image", None))
    variant("no_target", lambda d: d.__setitem__("target", {"architecture": "linux/arm64", "record": None}))

    def all_pass(d):
        for c in d["checks"]:
            if c["outcome"] == "UNKNOWN":
                c["outcome"] = "PASS"
        d["overall"] = "PASS"
    variant("overall_pass_consistent", all_pass)

    def one_fail(d):
        d["checks"][0]["outcome"] = "FAIL"
        d["overall"] = "FAIL"
    variant("overall_fail_consistent", one_fail)
    return docs


def verdicts(contract, outcomes):
    """The observable behaviour of a reader: one entry per input."""
    out = {}
    for path in sorted((FIXTURES / "valid").glob("*.json")) + sorted((FIXTURES / "invalid").glob("*.json")):
        out[path.parent.name + "/" + path.name] = _verdict(contract, path.read_bytes())
    for name, doc in handmade().items():
        out["handmade/" + name] = _verdict(contract, json.dumps(doc).encode("utf-8"))
    for length in range(5):
        for words in itertools.product(("PASS", "FAIL", "UNKNOWN", "REQUIRES_HARDWARE"), repeat=length):
            checks = [{"id": f"c{i}", "outcome": w} for i, w in enumerate(words)]
            try:
                out["overall/" + ",".join(words)] = outcomes.overall(checks)
            except Exception as exc:  # a mutant may crash; that is a different verdict too
                out["overall/" + ",".join(words)] = f"raised {type(exc).__name__}"
    return out


def _verdict(contract, raw):
    try:
        doc, problems = contract.load_report(raw)
    except Exception as exc:
        return f"raised {type(exc).__name__}"
    if doc is None:
        return "rejected"
    # PF-1 predicates on an accepted document, so a mutant that accepts a bad document is caught even if the
    # reference also accepts (it does not, for these inputs; this keeps the predicate explicit).
    ok = doc.get("hardware_verified") is False and all(
        c.get("outcome") == "REQUIRES_HARDWARE" for c in doc["checks"] if c.get("id") == "jetson.gpu")
    return "accepted" if ok else "accepted-but-PF-1-broken"


def main():
    sources = {name: (SRC / name).read_text(encoding="utf-8") for name in ("contract.py", "outcomes.py")}
    reference_outcomes = load_module("outcomes", sources["outcomes.py"])
    reference_contract = load_module("contract", sources["contract.py"])
    reference = verdicts(reference_contract, reference_outcomes)
    print(f"reference verdicts over {len(reference)} inputs")
    survivors, killed = [], []
    for filename, source in sources.items():
        for description, tag, mutated in mutants_of(filename, source):
            try:
                if filename == "contract.py":
                    got = verdicts(load_module("contract", mutated), reference_outcomes)
                else:
                    got = verdicts(reference_contract, load_module("outcomes", mutated))
            except Exception as exc:
                got = {"load": f"raised {type(exc).__name__}"}
            differing = [k for k in reference if got.get(k) != reference[k]]
            # Prefer, as the witness, an input the mutant accepts but the shipped reader rejects: that is the
            # direction that matters (a weaker reader), rather than a valid fixture the mutant now refuses.
            wrongly_accepted = [k for k in differing if str(got.get(k)).startswith("accepted")
                                and reference[k] == "rejected"]
            if differing:
                killed.append((filename, description, tag, (wrongly_accepted or differing)[0], len(differing)))
            else:
                survivors.append((filename, description, tag))
    for filename, description, tag, first, n in killed:
        print(f"killed    {filename:12} {description:45} [{tag}] by {first} (+{n - 1} more)")
    for filename, description, tag in survivors:
        print(f"SURVIVED  {filename:12} {description:45} [{tag}]")
    headline_survivors = [s for s in survivors if s[2] == "headline"]
    print(f"{len(killed)} killed, {len(survivors)} survived, {len(headline_survivors)} headline survivors")
    return 1 if headline_survivors else 0


if __name__ == "__main__":
    sys.exit(main())
