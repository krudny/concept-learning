import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.linear_model import LogisticRegression

from concept_learning.data import CUBDataset, cub_root
from concept_learning.sae import load_sae
from concept_learning.utils import load_config, load_json, new_run_dir, save_json

SPLITS = ("train", "val", "test")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Sparse linear classifier on merged SAE concepts.")
    parser.add_argument("--config", required=True)
    parser.add_argument("--concept-dir", required=True)
    parser.add_argument("--output-dir")
    return parser.parse_args(argv)


@torch.no_grad()
def concept_features(sae_dir, concepts):
    activation_dir = Path(load_json(Path(sae_dir) / "run_info.json")["activation_dir"])
    sae = load_sae(Path(sae_dir) / "sae.pt", "cpu")
    groups = np.zeros((len(concepts), concepts["concept_id"].max() + 1), dtype=np.float32)
    groups[np.arange(len(concepts)), concepts["concept_id"]] = 1
    features = {}
    for split in SPLITS:
        data = torch.load(activation_dir / f"activations_{split}.pt")
        activations = sae.encode(data["features"].float())[:, concepts["neuron"].tolist()].numpy()
        features[split] = (activations @ groups, data["labels"].numpy())
    return features, load_json(activation_dir / "run_info.json")


def main(argv=None):
    args = parse_args(argv)
    config = load_config(args.config)
    concept_dir = Path(args.concept_dir).resolve()
    sae_dir = load_json(concept_dir / "run_info.json")["sae_dir"]
    concepts = pd.read_csv(concept_dir / "concept_names_merged.csv")
    names = concepts.groupby("concept_id")["merged_name"].first().tolist()

    features, activation_info = concept_features(sae_dir, concepts)
    mean, std = features["train"][0].mean(0), features["train"][0].std(0) + 1e-8
    data = {split: ((x - mean) / std, y) for split, (x, y) in features.items()}

    results, best = [], None
    for C in config["concept_clf_C"]:
        model = LogisticRegression(l1_ratio=1, solver="saga", C=C, max_iter=1000).fit(*data["train"])
        row = {"C": C, **{f"{s}_accuracy": model.score(*data[s]) for s in SPLITS}, "avg_concepts_per_class": float((model.coef_ != 0).sum(1).mean())}
        results.append(row)
        print(", ".join(f"{k} {v:.4f}" for k, v in row.items()))
        if best is None or row["val_accuracy"] > best[0]["val_accuracy"]:
            best = (row, model)

    run_dir = new_run_dir(args.output_dir, "concept_classifier", f"conceptclf_{activation_info['backbone']}")
    row, model = best
    np.savez(run_dir / "model.npz", coef=model.coef_, intercept=model.intercept_, mean=mean, std=std)
    np.savez(run_dir / "features.npz", **{f"{s}_{k}": v for s, (x, y) in data.items() for k, v in (("x", x), ("y", y))})

    class_names = CUBDataset(cub_root()).class_names
    rows = []
    for label, weights in enumerate(model.coef_):
        for rank, k in enumerate(np.argsort(-weights)[:5], start=1):
            if weights[k] > 0:
                rows.append({"class": class_names[label], "rank": rank, "concept": names[k], "weight": weights[k]})
    pd.DataFrame(rows).to_csv(run_dir / "class_concepts.csv", index=False)

    save_json(run_dir / "metrics.json", {"best": row, "by_C": results, "resnet_accuracy": activation_info["classifier_accuracy"], "n_concepts": len(names)})
    save_json(run_dir / "run_info.json", {"concept_dir": str(concept_dir), "sae_dir": sae_dir, "concept_names": names, "config": config})
    print(f"Best C {row['C']}: test accuracy {row['test_accuracy']:.4f} (ResNet {activation_info['classifier_accuracy']['test']:.4f}). Saved to {run_dir}")


def explain(run_dir, idx, split="test", top=5):
    run_dir = Path(run_dir)
    model, data = np.load(run_dir / "model.npz"), np.load(run_dir / "features.npz")
    names = load_json(run_dir / "run_info.json")["concept_names"]
    x = data[f"{split}_x"][idx]
    predicted = int(np.argmax(model["coef"] @ x + model["intercept"]))
    contributions = model["coef"][predicted] * x
    order = np.argsort(-contributions)[:top]
    return predicted, int(data[f"{split}_y"][idx]), [(names[k], float(contributions[k])) for k in order]


if __name__ == "__main__":
    main()
