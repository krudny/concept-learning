import argparse
import math
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F

from concept_learning.data import CUBDataset, cub_root
from concept_learning.sae import load_sae
from concept_learning.utils import PROJECT_ROOT, load_config, load_json, new_run_dir, resolve_device, save_json

SPLITS = ("train", "val", "test")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Sparse linear classifier on merged SAE concepts.")
    parser.add_argument("--config", required=True)
    parser.add_argument("--concept-dir", required=True)
    parser.add_argument("--output-dir")
    parser.add_argument("--device")
    return parser.parse_args(argv)


def _relative_path(path):
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(resolved)


@torch.no_grad()
def concept_features(sae_dir, concepts, device):
    activation_dir = Path(load_json(Path(sae_dir) / "run_info.json")["activation_dir"])
    sae = load_sae(Path(sae_dir) / "sae.pt", device)
    neuron_indices = concepts["neuron"].tolist()
    groups = torch.zeros((len(concepts), int(concepts["concept_id"].max()) + 1), dtype=torch.float32, device=device)
    groups[torch.arange(len(concepts), device=device), torch.tensor(concepts["concept_id"].tolist(), device=device)] = 1.0
    features = {}
    for split in SPLITS:
        data = torch.load(activation_dir / f"activations_{split}.pt", map_location="cpu")
        activations = sae.encode(data["features"].float().to(device))[:, neuron_indices]
        features[split] = ((activations @ groups).cpu().numpy(), data["labels"].numpy())
    return features, load_json(activation_dir / "run_info.json")


@torch.no_grad()
def _lipschitz_step(x, n_power_iters=30):
    """Safe step size 1 / L for multinomial cross-entropy: L <= 0.5 * ||[X, 1]||_2^2 / N."""
    n, d = x.shape
    v = torch.ones(d + 1, dtype=x.dtype, device=x.device)
    v /= v.norm()
    for _ in range(n_power_iters):
        xv = x @ v[:-1] + v[-1]
        v_next = torch.empty_like(v)
        v_next[:-1] = x.T @ xv
        v_next[-1] = xv.sum()
        norm = v_next.norm()
        if norm == 0:
            return 1.0
        v = v_next / norm
    xv = x @ v[:-1] + v[-1]
    s_max_sq = (xv @ xv).item() * 1.02
    return 2.0 * n / max(s_max_sq, 1e-12)


@torch.no_grad()
def fit_l1_logistic(x_train, y_train, C, n_classes, device, step=None, max_iter=2000, tol=1e-4):
    """Multinomial L1-regularized logistic regression via accelerated proximal gradient (FISTA with adaptive restart).

    Minimizes (1 / N) * sum_i CE(W x_i + b, y_i) + (1 / (N * C)) * ||W||_1, matching sklearn's LogisticRegression(l1_ratio=1, C=C).
    """
    x = torch.as_tensor(x_train, dtype=torch.float32, device=device)
    y = torch.as_tensor(y_train, dtype=torch.long, device=device)
    n, d = x.shape
    if step is None:
        step = _lipschitz_step(x)
    l1 = 1.0 / (n * C)
    threshold = step * l1

    w = torch.zeros((n_classes, d), dtype=torch.float32, device=device)
    b = torch.zeros(n_classes, dtype=torch.float32, device=device)
    yw, yb = w.clone(), b.clone()
    t = 1.0
    row_idx = torch.arange(n, device=device)

    for iteration in range(1, max_iter + 1):
        probs = F.softmax(x @ yw.T + yb, dim=1)
        probs[row_idx, y] -= 1.0
        probs.div_(n)
        gw = probs.T @ x
        gb = probs.sum(0)

        u = yw - step * gw
        w_next = torch.sign(u) * torch.clamp(u.abs() - threshold, min=0.0)
        b_next = yb - step * gb

        if iteration % 10 == 0:
            grad_norm = max((w_next - yw).abs().max().item(), (b_next - yb).abs().max().item()) / step
            if grad_norm < tol:
                w, b = w_next, b_next
                break

        if ((yw - w_next) * (w_next - w)).sum() + ((yb - b_next) * (b_next - b)).sum() > 0:
            t = 1.0
            yw, yb = w_next.clone(), b_next.clone()
        else:
            t_next = 0.5 * (1.0 + math.sqrt(1.0 + 4.0 * t * t))
            beta = (t - 1.0) / t_next
            yw = w_next + beta * (w_next - w)
            yb = b_next + beta * (b_next - b)
            t = t_next

        w, b = w_next, b_next

    return w.cpu().numpy(), b.cpu().numpy()


def accuracy(x, y, coef, intercept):
    return float((np.argmax(x @ coef.T + intercept, axis=1) == y).mean())


def main(argv=None):
    args = parse_args(argv)
    config = load_config(args.config)
    device = resolve_device(args.device)
    concept_dir = Path(args.concept_dir)
    sae_dir = load_json(concept_dir / "run_info.json")["sae_dir"]
    concepts = pd.read_csv(concept_dir / "concept_names_merged.csv")
    names = concepts.groupby("concept_id")["merged_name"].first().tolist()
    class_names = CUBDataset(cub_root()).class_names

    features, activation_info = concept_features(sae_dir, concepts, device)
    mean, std = features["train"][0].mean(0), features["train"][0].std(0) + 1e-8
    data = {split: ((x - mean) / std, y) for split, (x, y) in features.items()}

    x_train_gpu = torch.as_tensor(data["train"][0], dtype=torch.float32, device=device)
    step = _lipschitz_step(x_train_gpu)

    results, best = [], None
    for C in config["concept_clf_C"]:
        coef, intercept = fit_l1_logistic(x_train_gpu, data["train"][1], C, len(class_names), device, step=step)
        row = {
            "C": C,
            **{f"{s}_accuracy": accuracy(*data[s], coef, intercept) for s in SPLITS},
            "avg_concepts_per_class": float((coef != 0).sum(1).mean()),
        }
        results.append(row)
        print(", ".join(f"{k} {v:.4f}" for k, v in row.items()))
        if best is None or row["val_accuracy"] > best[0]["val_accuracy"]:
            best = (row, coef, intercept)

    run_dir = new_run_dir(args.output_dir, "concept_classifier", f"conceptclf_{activation_info['backbone']}")
    row, coef, intercept = best
    np.savez(run_dir / "model.npz", coef=coef, intercept=intercept, mean=mean, std=std)
    np.savez(run_dir / "features.npz", **{f"{s}_{k}": v for s, (x, y) in data.items() for k, v in (("x", x), ("y", y))})

    rows = []
    for label, weights in enumerate(coef):
        for rank, k in enumerate(np.argsort(-weights)[:5], start=1):
            if weights[k] > 0:
                rows.append({"class": class_names[label], "rank": rank, "concept": names[k], "weight": float(weights[k])})
    pd.DataFrame(rows).to_csv(run_dir / "class_concepts.csv", index=False)

    save_json(run_dir / "metrics.json", {"best": row, "by_C": results, "resnet_accuracy": activation_info["classifier_accuracy"], "n_concepts": len(names)})
    save_json(run_dir / "run_info.json", {"concept_dir": _relative_path(concept_dir), "sae_dir": sae_dir, "concept_names": names, "device": str(device), "config": config})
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
