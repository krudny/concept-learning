import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.sparse.csgraph import connected_components

from concept_learning.llm import embed
from concept_learning.utils import load_config


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Merge concept names whose embeddings are nearly identical.")
    parser.add_argument("--config", required=True)
    parser.add_argument("--concept-dir", required=True)
    parser.add_argument("--threshold", type=float)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    config = load_config(args.config)
    threshold = args.threshold or config["merge_similarity_threshold"]
    concept_dir = Path(args.concept_dir)

    names = pd.read_csv(concept_dir / "concept_names.csv")
    vectors = embed([f"a visual attribute of a bird: {name}" for name in names["concept_name"]], config)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    similarity = vectors @ vectors.T

    _, names["concept_id"] = connected_components(similarity >= threshold, directed=False)
    leaders = names.sort_values("n_active_images", ascending=False).groupby("concept_id")["concept_name"].first()
    names["merged_name"] = names["concept_id"].map(leaders)
    names[["neuron", "concept_name", "concept_id", "merged_name"]].to_csv(concept_dir / "concept_names_merged.csv", index=False)

    lines = [f"Threshold: {threshold}", f"Concepts before merging: {len(names)}", f"Concepts after merging: {names['concept_id'].nunique()}", "", "Merged groups:"]
    for concept_id, group in names.groupby("concept_id"):
        if len(group) > 1:
            lines.append(f"  {leaders[concept_id]}: " + " | ".join(f"{n} ({c})" for n, c in zip(group["concept_name"], group["neuron"])))

    i, j = np.triu_indices(len(names), k=1)
    below = similarity[i, j] < threshold
    i, j, scores = i[below], j[below], similarity[i, j][below]
    lines += ["", "Closest pairs below the threshold:"]
    for k in np.argsort(-scores)[:20]:
        lines.append(f"  {scores[k]:.3f}  {names['concept_name'][i[k]]}  |  {names['concept_name'][j[k]]}")

    (concept_dir / "merge_report.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[:3]))


if __name__ == "__main__":
    main()
