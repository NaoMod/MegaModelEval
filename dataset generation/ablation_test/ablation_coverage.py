"""Ablation study (removed-tool detection): reproduces the 8/10 result, counts how many
instructions detect each removed tool, and how many instructions require each removed
tool in the seed dataset and in the complete augmented dataset. Detection rule as in
instruction_analysis.py: a removed tool is detected when an instruction expecting it
fails with the tools removed but succeeds without removal.

Run: python3 ablation_resampling.py
"""
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REDUCED = ROOT / "dataset generation/ablation_test/agent_execution_results_MCPAgent_reduced_tools_20251020_122115.json"
BASELINE = ROOT / "regression_testing/agent_version_logs/agent_execution_results_MCPAgent_baseline_20251020_134540.json"
SEEDS = ROOT / "dataset generation/ablation_test/agent_execution_results_MCPAgent_seeds_baseline_20251030_142008.json"
FULL = [ROOT / "dataset generation/outputs/atl_tools/simple_500_dataset.json",
        ROOT / "dataset generation/outputs/atl_tools/multi_500_dataset.json"]
REMOVED = [f"{kind}_{t}" for t in ("KM32EMF", "MySQL2KM3", "Families2Persons", "XML2Ant", "Make2Ant")
           for kind in ("list_transformation", "apply")]
REMOVED = [r + ("_tool" if r.startswith("list") else "_transformation_tool") for r in REMOVED]


def tool(api):
    base, _, act = api.partition(".")
    return {"get_tool": f"list_transformation_{base}_tool", "apply": f"apply_{base}_transformation_tool"}.get(act, api)


def score(e):  # same scoring as instruction_analysis.py
    exp = [tool(a) for a in e.get("expected_apis", [])]
    ok = [r["tool_name"] for r in e["execution_results"] if r.get("success")]
    if not exp:
        return 0.0, exp, ok
    if len(exp) == 1:
        return float(exp[0] in ok), exp, ok
    return min(sum((0.5 if len(exp) == 2 else 1 / len(exp)) for t in exp if t in ok), 1.0), exp, ok


reduced = json.load(open(REDUCED))
baseline = {e["instruction"]: e for e in json.load(open(BASELINE))}
detected_by = []  # removed tools detected by each instruction
for e in reduced:
    s_red, exp, ok = score(e)
    s_base = score(baseline[e["instruction"]])[0]
    detected_by.append({t for t in exp if t in REMOVED and t not in ok} if s_red < 1 and s_base == 1 else set())

detected = set().union(*detected_by)
print(f"Detected in the sample: {len(detected)}/10; not detected: {sorted(set(REMOVED) - detected)}")

print("Detecting instructions per detected tool:", dict(Counter(t for d in detected_by for t in d)))

seeds = json.load(open(SEEDS))
print(f"Removed tools required in the seed dataset ({len(seeds)} instructions):",
      sorted({tool(a) for e in seeds for a in e["expected_apis"]} & set(REMOVED)))

full = [e for f in FULL for e in json.load(open(f))]
print("Instructions per removed tool in the full augmented dataset:")
for t in REMOVED:
    print(f"  {t:45s} {sum(any(tool(a['api_name']) == t for a in e['relevant_apis']) for e in full)}")
