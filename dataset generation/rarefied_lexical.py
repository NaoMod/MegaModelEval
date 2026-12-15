"""Table 5, equal-size comparison (rarefaction).

Vocabulary size and unique 3-grams grow non-linearly with corpus size, so within each
group (single-tool, multi-tool) the larger dataset is subsampled to the size of the
smaller one, 1000 times without replacement (seed 42); mean and sd are reported.
Uses the tokenization of analyze_dataset_diversity.py.

Run: python3 rarefied_lexical.py [path/to/toolllm_1000_dataset.json]
"""
import sys
import random
import statistics as st
from analyze_dataset_diversity import (
    OUTPUT_DIR, load_megamodel_instructions, load_and_split_generated_instructions,
    compute_vocabulary_size, compute_unique_ngrams,
)

DRAWS, SEED = 1000, 42
METRICS = {"Vocabulary Size": compute_vocabulary_size, "Unique 3-grams": compute_unique_ngrams}

toolllm = load_and_split_generated_instructions(
    sys.argv[1] if len(sys.argv) > 1 else OUTPUT_DIR / "toolllm_1000_dataset.json")
groups = {
    "single": (load_megamodel_instructions(OUTPUT_DIR / "atl_tools" / "simple_500_dataset.json"), toolllm["single"]),
    "multi": (load_megamodel_instructions(OUTPUT_DIR / "atl_tools" / "multi_500_dataset.json"), toolllm["multi"]),
}

for group, (megamodel, baseline) in groups.items():
    n = min(len(megamodel), len(baseline))
    print(f"\n== {group}-tool: megamodel {len(megamodel)}, ToolLLM {len(baseline)} -> n = {n}")
    for metric, fn in METRICS.items():
        for name, texts in (("Megamodel", megamodel), ("ToolLLM", baseline)):
            rng = random.Random(SEED)
            vals = [fn(rng.sample(texts, n)) for _ in range(DRAWS)] if len(texts) > n else [fn(texts)]
            sd = f" ± {st.stdev(vals):.1f}  (min {min(vals)}, max {max(vals)})" if len(vals) > 1 else "  (full dataset)"
            print(f"  {metric:16s} {name:9s}: {st.mean(vals):.1f}{sd}")
