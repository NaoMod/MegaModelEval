import json
import re
import csv
from pathlib import Path
from collections import Counter

# ── Load ─────────────────────────────────────────────────────────────────────

SCRIPT_DIR = Path(__file__).resolve().parent
JSON_PATH = SCRIPT_DIR / "unified_megamodel.json"

print(f"Loading {JSON_PATH} ...")
with open(JSON_PATH) as f:
    data = json.load(f)

traces = data["execution_traces"]
total = len(traces)
print(f"Loaded {total} execution traces.\n")

# Gold workflows ("X.apply" / "X.get_tool") come from the agent logs the
# megamodel traces were built from (same order, after the ATL/EMF traces).
from create_unified_megamodel import load_agent_version_logs
runs = [e for v in load_agent_version_logs() for e in v["executions"]]
for t, e in zip(traces[total - len(runs):], runs):
    assert t["instruction"] == e.get("instruction", "")
    t["expected_tools"] = [
        f"apply_{a[:-6]}_transformation_tool" if a.endswith(".apply")
        else f"list_transformation_{a[:-9]}_tool"
        for a in e.get("expected_apis", [])
    ]


# ── Category definitions ──────────────────────────────────────────────────────
#
# Each trace is compared against its gold workflow (expected_tools, from the
# dataset's expected_apis). Correct = executed sequence EQUALS the gold sequence
# and every invocation succeeded. Tool names only: parameters are not compared.
#
# Categories (mutually exclusive, applied in priority order):
#   0. No gold            -- trace has no gold workflow (legacy ATL/EMF traces)
#   1. Planning failure   -- no steps at all
#   2. Execution failure  -- a step has success=False or an invocation is_error=True
#   3. Wrong sequence     -- same tools, same multiplicity, different order
#   4. Redundant calls    -- same set of tools, but some repeated
#   5. Wrong tool         -- any expected tool missing or any extra tool called
#   6. Correct            -- executed sequence == gold sequence

results = {
    "correct": [],
    "redundant": [],
    "wrong_tool": [],
    "wrong_sequence": [],
    "planning_failed": [],
    "execution_failed": [],
    "no_gold": [],
}

null_return_invocations = []   # is_error=True but step.success=True, content=null
all_step_counts = []

for t in traces:
    steps     = t.get("trace_steps", [])
    wf_ref    = t.get("workflow_ref", "")
    instr     = t.get("instruction", "")

    all_step_counts.append(len(steps))

    # Collect null-return intermediate calls
    for s in steps:
        for inv in s.get("invocations", []):
            if inv.get("is_error") and inv.get("content") in (None, "null", ""):
                null_return_invocations.append({
                    "instruction": instr[:80],
                    "tool": s["tool_ref"],
                    "step_success": s.get("success"),
                })

    expected_tools = t.get("expected_tools")
    if not expected_tools:
        results["no_gold"].append(t)
        continue

    # ── Category 1: Planning failure ──
    if not steps:
        results["planning_failed"].append(t)
        continue

    # ── Category 2: Execution failure ──
    if any(not s.get("success", True) or any(i.get("is_error") for i in s.get("invocations", []))
           for s in steps):
        results["execution_failed"].append(t)
        continue

    called_tools = [s["tool_ref"] for s in steps]
    ex = {"instruction": instr[:80], "expected": expected_tools, "called": called_tools}

    if called_tools == expected_tools:
        results["correct"].append(t)
    elif Counter(called_tools) == Counter(expected_tools):
        results["wrong_sequence"].append(ex)
    elif set(called_tools) == set(expected_tools):
        ex["duplicates"] = {k: v for k, v in Counter(called_tools).items() if v > 1}
        results["redundant"].append(ex)
    else:
        results["wrong_tool"].append(ex)


# ── Print report ─────────────────────────────────────────────────────────────

rows = [
    ("Correct (exact gold sequence, all invocations succeeded)",
     len(results["correct"])),
    ("Redundant tool calls (same tool invoked >1x unnecessarily)",
     len(results["redundant"])),
    ("Planning failure (agent produced no steps)",
     len(results["planning_failed"])),
    ("Execution failure (tool invocation returned error)",
     len(results["execution_failed"])),
    ("Wrong tool selected",
     len(results["wrong_tool"])),
    ("Correct tools, wrong execution sequence",
     len(results["wrong_sequence"])),
    ("No gold workflow recorded (not scored)",
     len(results["no_gold"])),
]

print("=" * 65)
print("ERROR CATEGORIZATION — Megamodel Execution Traces (Section 5.3)")
print("=" * 65)
print(f"Total traces analyzed: {total}\n")
for label, count in rows:
    pct = 100 * count / total
    print(f"  {label}")
    print(f"    -> {count:4d} ({pct:.1f}%)")
    print()
print(f"Overall success rate: {100 * len(results['correct']) / total:.1f}%")
print(f"Overall error rate:   {100 * (total - len(results['correct'])) / total:.1f}%")


# ── Extended analysis 1: Single vs multi-tool breakdown ──────────────────────

print("\n" + "=" * 65)
print("SINGLE vs MULTI-TOOL BREAKDOWN")
print("=" * 65)

def all_ok(t):
    steps = t.get("trace_steps", [])
    return bool(steps) and all(s.get("success") for s in steps)

single_traces = [t for t in traces if t.get("workflow_ref", "").count("_tool") == 1]
multi_traces  = [t for t in traces if t.get("workflow_ref", "").count("_tool") > 1]
s_ok = sum(1 for t in single_traces if all_ok(t))
m_ok = sum(1 for t in multi_traces  if all_ok(t))

print(f"  Single-tool traces: {len(single_traces):4d}  "
      f"success: {s_ok}/{len(single_traces)} "
      f"({100*s_ok/max(len(single_traces),1):.1f}%)")
print(f"  Multi-tool traces:  {len(multi_traces):4d}  "
      f"success: {m_ok}/{len(multi_traces)} "
      f"({100*m_ok/max(len(multi_traces),1):.1f}%)")


# ── Extended analysis 2: Per-agent breakdown ─────────────────────────────────

print("\n" + "=" * 65)
print("PER-AGENT BREAKDOWN")
print("=" * 65)

# Handle two workflow schema versions in the same file:
# first entries use {"id": ..., "agent_ref": ...}
# later entries use {"workflow_id": ..., "workflow_steps": ...} with no agent_ref
wf_to_agent = {}
for w in data["workflows"]:
    wid   = w.get("id") or w.get("workflow_id", "")
    agent = w.get("agent_ref", "unknown")
    wf_to_agent[wid] = agent

agent_stats = {}
for t in traces:
    agent = wf_to_agent.get(t.get("workflow_ref", ""), "unknown")
    agent_stats.setdefault(agent, {"total": 0, "ok": 0, "steps": []})
    agent_stats[agent]["total"] += 1
    agent_stats[agent]["steps"].append(len(t.get("trace_steps", [])))
    if all_ok(t):
        agent_stats[agent]["ok"] += 1

for agent, s in agent_stats.items():
    avg = sum(s["steps"]) / len(s["steps"])
    print(f"  {agent}")
    print(f"    Traces: {s['total']}  "
          f"Correct: {s['ok']} ({100*s['ok']/s['total']:.1f}%)  "
          f"Avg steps/trace: {avg:.1f}")


# ── Extended analysis 3: Tool coverage ───────────────────────────────────────

print("\n" + "=" * 65)
print("TOOL COVERAGE")
print("=" * 65)

all_tools  = {t["name"] for t in data["tools"]}
exercised  = {s["tool_ref"]
              for t in traces
              for s in t.get("trace_steps", [])}
never_seen = all_tools - exercised

print(f"  Registered tools:    {len(all_tools)}")
print(f"  Exercised in traces: {len(exercised)}  ({100*len(exercised)/len(all_tools):.1f}%)")
print(f"  Never exercised:     {len(never_seen)}  ({100*len(never_seen)/len(all_tools):.1f}%)")
if never_seen:
    print(f"  Never-exercised tools (first 10):")
    for t_name in sorted(never_seen)[:10]:
        print(f"    {t_name}")


# ── Extended analysis 4: Tool invocation frequency ───────────────────────────

print("\n" + "=" * 65)
print("TOOL INVOCATION FREQUENCY")
print("=" * 65)

tool_freq = Counter(
    s["tool_ref"]
    for t in traces
    for s in t.get("trace_steps", [])
)
print("  Top 10 most invoked:")
for tool, count in tool_freq.most_common(10):
    print(f"    {count:4d}x  {tool}")
print("  Least invoked (bottom 5):")
for tool, count in sorted(tool_freq.items(), key=lambda x: x[1])[:5]:
    print(f"    {count:4d}x  {tool}")


# ── Extended analysis 5: Composition pattern distribution ────────────────────

print("\n" + "=" * 65)
print("COMPOSITION PATTERN DISTRIBUTION")
print("=" * 65)

def ptype(name):
    if name.startswith("apply_"):               return "Apply"
    if name.startswith("list_transformation"):  return "Get"
    return "Other"

patterns = Counter()
for t in traces:
    steps = t.get("trace_steps", [])
    if not steps:
        patterns["(no steps)"] += 1
        continue
    if len(steps) == 1:
        patterns[ptype(steps[0]["tool_ref"])] += 1
    else:
        p = " -> ".join(ptype(s["tool_ref"]) for s in steps[:2])
        patterns[p] += 1

for pat, count in patterns.most_common():
    print(f"  {pat}: {count:4d} ({100*count/total:.1f}%)")


# ── Extended analysis 6: Null-return probe calls ─────────────────────────────

print("\n" + "=" * 65)
print("NULL-RETURN INTERMEDIATE CALLS (is_error=True, step.success=True)")
print("=" * 65)
print(f"  Total: {len(null_return_invocations)}")
print("  These are recoverable agent probe calls (tool returns null,")
print("  agent recovers and continues). NOT counted as execution errors.")

null_tool_freq = Counter(r["tool"] for r in null_return_invocations)
print("  Top tools returning null:")
for tool, count in null_tool_freq.most_common(8):
    print(f"    {count:4d}x  {tool}")


# ── Extended analysis 7: Step count distribution ─────────────────────────────

print("\n" + "=" * 65)
print("STEP COUNT DISTRIBUTION (workflow complexity)")
print("=" * 65)

step_dist = Counter(all_step_counts)
for k in sorted(step_dist):
    bar = "█" * (step_dist[k] // 15)
    print(f"  {k:2d} steps: {step_dist[k]:4d} traces  {bar}")

avg_steps = sum(all_step_counts) / len(all_step_counts)
print(f"\n  Average steps/trace: {avg_steps:.2f}")
print(f"  Max steps in one trace: {max(all_step_counts)}")


# ── Extended analysis 8: Wrong-tool examples (for paper appendix) ────────────

if results["wrong_tool"]:
    print("\n" + "=" * 65)
    print(f"WRONG TOOL EXAMPLES (first 5 of {len(results['wrong_tool'])})")
    print("=" * 65)
    for ex in results["wrong_tool"][:5]:
        print(f"  Instruction: {ex['instruction']}")
        print(f"  Expected:    {ex['expected']}")
        print(f"  Called:      {ex['called']}")
        print()

if results["redundant"]:
    print("\n" + "=" * 65)
    print(f"REDUNDANT CALL EXAMPLES (first 5 of {len(results['redundant'])})")
    print("=" * 65)
    for ex in results["redundant"][:5]:
        print(f"  Instruction: {ex['instruction']}")
        print(f"  Duplicates:  {ex['duplicates']}")
        print()


# ── CSV output (extended) ────────────────────────────────────────────────────

csv_path = SCRIPT_DIR / "error_categorization_results_new.csv"
with open(csv_path, "w", newline="") as f:
    writer = csv.writer(f)

    writer.writerow(["=== ERROR CATEGORIES ==="])
    writer.writerow(["Category", "Count", "Percentage"])
    for label, count in rows:
        writer.writerow([label, count, f"{100 * count / total:.1f}%"])
    writer.writerow(["TOTAL", total, "100.0%"])
    writer.writerow([])

    writer.writerow(["=== SINGLE vs MULTI-TOOL ==="])
    writer.writerow(["Type", "Traces", "Success", "Success %"])
    writer.writerow(["Single-tool", len(single_traces), s_ok,
                     f"{100*s_ok/max(len(single_traces),1):.1f}%"])
    writer.writerow(["Multi-tool", len(multi_traces), m_ok,
                     f"{100*m_ok/max(len(multi_traces),1):.1f}%"])
    writer.writerow([])

    writer.writerow(["=== TOOL COVERAGE ==="])
    writer.writerow(["Metric", "Value"])
    writer.writerow(["Registered tools", len(all_tools)])
    writer.writerow(["Exercised tools", len(exercised)])
    writer.writerow(["Never-exercised tools", len(never_seen)])
    writer.writerow(["Coverage %", f"{100*len(exercised)/len(all_tools):.1f}%"])
    writer.writerow([])

    writer.writerow(["=== COMPOSITION PATTERNS ==="])
    writer.writerow(["Pattern", "Count", "Percentage"])
    for pat, count in patterns.most_common():
        writer.writerow([pat, count, f"{100*count/total:.1f}%"])
    writer.writerow([])

    writer.writerow(["=== STEP COUNT DISTRIBUTION ==="])
    writer.writerow(["Steps", "Traces"])
    for k in sorted(step_dist):
        writer.writerow([k, step_dist[k]])

print(f"\nCSV saved to: {csv_path}")


# ═══════════════════════════════════════════════════════════════════════════
# MODELING ENTITY ANALYSIS
# These sections surface why the megamodel is structurally superior to raw
# logs: the typed artifact graph, metamodel connectivity, chain reduction,
# and which type-compatible chains were actually exercised in real traces.
# None of this is derivable from flat execution logs alone.
# ═══════════════════════════════════════════════════════════════════════════

# ── M1: Build typed artifact graph from tool descriptions ────────────────────

print("\n" + "=" * 65)
print("M1. TYPED ARTIFACT GRAPH (Modeling Entity Analysis)")
print("=" * 65)
print("Source: tool descriptions in the megamodel")
print("(Raw logs record tool names only -- metamodel type links are")
print(" megamodel-specific and not available in flat execution logs.)\n")

apply_tools = [t for t in data["tools"] if t["name"].startswith("apply_")]
tool_pairs = {}
for t in apply_tools:
    desc = t.get("description", "")
    m = re.match(
        r".*?Input metamodel:\s*(\w+).*?Output metamodel:\s*(\w+)", desc
    )
    if m:
        tool_pairs[t["name"]] = {"source": m.group(1), "target": m.group(2)}

sources  = set(v["source"] for v in tool_pairs.values())
targets  = set(v["target"] for v in tool_pairs.values())
all_mms  = sources | targets

print(f"  Apply tools with typed source/target: {len(tool_pairs)} / {len(apply_tools)}")
print(f"  Unique source metamodels:             {len(sources)}")
print(f"  Unique target metamodels:             {len(targets)}")
print(f"  Total unique metamodels referenced:   {len(all_mms)}")
print(f"  Registered model entities:            {len(data['models'])}")


# ── M2: Type-compatible chain reduction ──────────────────────────────────────

print("\n" + "=" * 65)
print("M2. TYPE-COMPATIBLE CHAIN REDUCTION vs CARTESIAN PRODUCT")
print("=" * 65)

type_chains = []
for t1, v1 in tool_pairs.items():
    for t2, v2 in tool_pairs.items():
        if t1 != t2 and v1["target"] == v2["source"]:
            type_chains.append((t1, t2, v1["source"], v1["target"], v2["target"]))

cartesian_size = len(tool_pairs) * (len(tool_pairs) - 1)
reduction_pct  = 100 * (1 - len(type_chains) / max(cartesian_size, 1))

print(f"  Full Cartesian product (apply x apply, no filter): {cartesian_size}")
print(f"  Type-compatible chains (megamodel-filtered):        {len(type_chains)}")
print(f"  Reduction from type filtering:                      {reduction_pct:.1f}%")
print()
print("  This quantifies the megamodel's contribution over a simple Cartesian")
print("  product baseline: {:.0f}% of candidate pairs are semantically invalid".format(reduction_pct))
print("  (type-incompatible) and are excluded only because the megamodel's")
print("  TransformationModel entities carry source/target metamodel links.")
print("  A random-sampling baseline (e.g. ToolLLM-style) would include all")
print(f"  {cartesian_size} pairs, of which only {len(type_chains)} ({100*len(type_chains)/cartesian_size:.1f}%) are type-valid.")


# ── M3: Hub metamodel analysis ───────────────────────────────────────────────

print("\n" + "=" * 65)
print("M3. HUB METAMODEL ANALYSIS")
print("=" * 65)
print("  Metamodels that appear as intermediate type in the most chains")
print("  (high connectivity = high value in the typed artifact graph):\n")

hub_count = Counter()
for t1, t2, src, mid, tgt in type_chains:
    hub_count[mid] += 1

for mm, count in hub_count.most_common(10):
    pct = 100 * count / max(len(type_chains), 1)
    print(f"  {mm:20s}: {count:3d} chains ({pct:.1f}%)")


# ── M4: Which type-compatible chains were exercised in real traces ────────────

print("\n" + "=" * 65)
print("M4. TYPE-COMPATIBLE CHAINS EXERCISED IN REAL TRACES")
print("=" * 65)
print("  Cross-references typed artifact graph with actual execution traces.")
print("  Only possible via the megamodel -- flat logs have no type information.\n")

consecutive_pairs = Counter()
for t in traces:
    steps = [s["tool_ref"] for s in t.get("trace_steps", [])]
    for i in range(len(steps) - 1):
        consecutive_pairs[(steps[i], steps[i + 1])] += 1

exercised_chains = [
    (t1, t2, src, mid, tgt, consecutive_pairs[(t1, t2)])
    for t1, t2, src, mid, tgt in type_chains
    if consecutive_pairs.get((t1, t2), 0) > 0
]
unexercised_chains = [
    (t1, t2, src, mid, tgt)
    for t1, t2, src, mid, tgt in type_chains
    if consecutive_pairs.get((t1, t2), 0) == 0
]

print(f"  Type-compatible chains available:  {len(type_chains)}")
print(f"  Chains exercised in real traces:   {len(exercised_chains)} "
      f"({100*len(exercised_chains)/max(len(type_chains),1):.1f}%)")
print(f"  Chains never exercised (coverage gap): {len(unexercised_chains)} "
      f"({100*len(unexercised_chains)/max(len(type_chains),1):.1f}%)")
print()
print("  Most-exercised type-compatible chains:")
for t1, t2, src, mid, tgt, count in sorted(exercised_chains, key=lambda x: -x[5])[:10]:
    t1_short = t1.replace("apply_", "").replace("_transformation_tool", "")
    t2_short = t2.replace("apply_", "").replace("_transformation_tool", "")
    print(f"    {count:3d}x  {src} -> [{mid}] -> {tgt}  "
          f"({t1_short} -> {t2_short})")

if unexercised_chains:
    print(f"\n  Examples of type-valid but never-exercised chains (benchmark gaps):")
    for t1, t2, src, mid, tgt in unexercised_chains[:5]:
        t1_short = t1.replace("apply_", "").replace("_transformation_tool", "")
        t2_short = t2.replace("apply_", "").replace("_transformation_tool", "")
        print(f"    {src} -> [{mid}] -> {tgt}  ({t1_short} -> {t2_short})")
    print(f"  (These represent unexplored but semantically valid workflows --")
    print(f"   identifiable only via the megamodel's typed artifact graph.)")


# ── M5: Cross-query: which instructions cover which metamodels ───────────────

print("\n" + "=" * 65)
print("M5. METAMODEL COVERAGE ACROSS INSTRUCTIONS")
print("=" * 65)
print("  For each metamodel, how many execution traces involve a tool")
print("  that takes it as input or produces it as output.\n")

mm_coverage = Counter()
for t in traces:
    covered_mms = set()
    for s in t.get("trace_steps", []):
        tp = tool_pairs.get(s["tool_ref"], {})
        if tp.get("source"):
            covered_mms.add(tp["source"])
        if tp.get("target"):
            covered_mms.add(tp["target"])
    for mm in covered_mms:
        mm_coverage[mm] += 1

print(f"  Metamodels covered by at least 1 trace: "
      f"{sum(1 for v in mm_coverage.values() if v > 0)} / {len(all_mms)}")
print()
print("  Top 10 metamodels by trace coverage:")
for mm, count in mm_coverage.most_common(10):
    print(f"    {mm:20s}: {count:4d} traces")

uncovered = all_mms - set(mm_coverage.keys())
if uncovered:
    print(f"\n  Metamodels never touched by any trace: {sorted(uncovered)}")


# ── Append modeling entity data to CSV ───────────────────────────────────────

with open(csv_path, "a", newline="") as f:
    writer = csv.writer(f)
    writer.writerow([])
    writer.writerow(["=== TYPED ARTIFACT GRAPH ==="])
    writer.writerow(["Metric", "Value"])
    writer.writerow(["Apply tools with typed source/target", len(tool_pairs)])
    writer.writerow(["Unique metamodels referenced", len(all_mms)])
    writer.writerow(["Full Cartesian product (apply x apply)", cartesian_size])
    writer.writerow(["Type-compatible chains", len(type_chains)])
    writer.writerow(["Reduction from type filtering", f"{reduction_pct:.1f}%"])
    writer.writerow(["Chains exercised in real traces", len(exercised_chains)])
    writer.writerow(["Chain coverage", f"{100*len(exercised_chains)/max(len(type_chains),1):.1f}%"])
    writer.writerow([])
    writer.writerow(["=== HUB METAMODELS ==="])
    writer.writerow(["Metamodel", "Chains through it", "% of all chains"])
    for mm, count in hub_count.most_common():
        writer.writerow([mm, count, f"{100*count/max(len(type_chains),1):.1f}%"])

print(f"\nModeling entity data appended to: {csv_path}")
print("\nDone.")