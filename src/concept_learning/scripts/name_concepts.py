import argparse
import csv
from pathlib import Path

from concept_learning.llm import DailyQuotaReached
from concept_learning.naming import PROMPT_AFTER_IMAGES, PROMPT_BEFORE_IMAGES, SYSTEM_PROMPT, name_neuron
from concept_learning.topk import NeuronExplorer, latest_run
from concept_learning.utils import load_config, load_json, new_run_dir, save_json

FIELDS = ["neuron", "concept_name", "class_leak", "n_active_images", "top_classes"]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Name SAE neurons with Gemini.")
    parser.add_argument("--config", required=True)
    parser.add_argument("--sae-dir")
    parser.add_argument("--model")
    parser.add_argument("--neurons", help="Range of positions in kept_indices, e.g. 0-10.")
    parser.add_argument("--resume", help="Existing outputs/concepts/<run> to continue.")
    parser.add_argument("--output-dir")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    config = load_config(args.config)

    if args.resume:
        run_dir = Path(args.resume)
        info = load_json(run_dir / "run_info.json")
        sae_dir, config["llm_model"] = Path(info["sae_dir"]), args.model or info["model"]
    else:
        sae_dir = Path(args.sae_dir or latest_run("sae")).resolve()
        config["llm_model"] = args.model or config["llm_model"]
        backbone = load_json(Path(load_json(sae_dir / "run_info.json")["activation_dir"]) / "run_info.json")["backbone"]
        run_dir = new_run_dir(args.output_dir, "concepts", f"concepts_{backbone}")
        save_json(run_dir / "run_info.json", {
            "sae_dir": str(sae_dir),
            "model": config["llm_model"],
            "config": config,
            "system_prompt": SYSTEM_PROMPT,
            "prompt_before_images": PROMPT_BEFORE_IMAGES,
            "prompt_after_images": PROMPT_AFTER_IMAGES,
        })
    print(f"Saving concept names to {run_dir}")
    (run_dir / "examples").mkdir(exist_ok=True)

    explorer = NeuronExplorer(sae_dir)
    neurons = explorer.kept_indices
    if args.neurons:
        start, end = map(int, args.neurons.split("-"))
        neurons = neurons[start:end]

    csv_path = run_dir / "concept_names.csv"
    done = {int(row["neuron"]) for row in csv.DictReader(csv_path.open())} if csv_path.exists() else set()
    todo = [n for n in neurons if n not in done]
    print(f"{len(done)} neurons already named, {len(todo)} to go")

    with csv_path.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if f.tell() == 0:
            writer.writeheader()
        for i, neuron in enumerate(todo, start=1):
            try:
                row, grid = name_neuron(explorer, neuron, config)
            except DailyQuotaReached as error:
                print(f"\nDaily limit reached ({error}). Named {i - 1} neurons in this run. Resume tomorrow with:")
                print(f"  python -m concept_learning.scripts.name_concepts --config {args.config} --resume {run_dir}")
                return
            grid.save(run_dir / "examples" / f"{neuron}.jpg")
            writer.writerow(row)
            f.flush()
            print(f"[{i}/{len(todo)}] neuron {neuron}: {row['concept_name']}" + (" (class leak)" if row["class_leak"] else ""))


if __name__ == "__main__":
    main()
