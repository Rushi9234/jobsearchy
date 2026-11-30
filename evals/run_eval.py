"""
evals/run_eval.py — Automated Evaluation Harness for Searchy Matcher.
Computes NDCG@10, Precision@5, and Mean Reciprocal Rank (MRR) across benchmark profiles.
Generates structured JSON reports and supports comparing two benchmark runs via --compare.
"""

import sys
import os
import json
import csv
import math
import random
import argparse
from datetime import datetime
from typing import List, Dict, Tuple, Any

# Ensure parent directory is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from utils.matcher import batch_score


def compute_dcg(labels: List[int], k: int = 10) -> float:
    """Computes Discounted Cumulative Gain at rank k."""
    dcg = 0.0
    for i, label in enumerate(labels[:k]):
        gain = (2 ** label) - 1.0
        discount = math.log2(i + 2)  # i=0 -> log2(2) = 1.0
        dcg += gain / discount
    return dcg


def compute_ndcg_at_k(ranked_labels: List[int], ideal_labels: List[int], k: int = 10) -> float:
    """Computes Normalized Discounted Cumulative Gain at rank k."""
    dcg = compute_dcg(ranked_labels, k)
    idcg = compute_dcg(sorted(ideal_labels, reverse=True), k)
    if idcg <= 0.0:
        return 0.0
    return min(1.0, dcg / idcg)


def compute_precision_at_k(ranked_labels: List[int], k: int = 5) -> float:
    """Precision@k: proportion of top-k items that are relevant (label >= 1)."""
    top_k = ranked_labels[:k]
    if not top_k:
        return 0.0
    relevant = sum(1 for label in top_k if label >= 1)
    return relevant / float(k)


def compute_mrr(ranked_labels: List[int]) -> float:
    """Mean Reciprocal Rank: reciprocal of the rank position of the first relevant item."""
    for rank_idx, label in enumerate(ranked_labels, 1):
        if label >= 1:
            return 1.0 / float(rank_idx)
    return 0.0


def load_dataset() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[Tuple[str, str], int]]:
    """Loads profiles, jobs snapshot, and labelled ground truth pairs."""
    base_dir = os.path.dirname(__file__)

    # 1. Load profiles
    profiles_dir = os.path.join(base_dir, "profiles")
    profiles = []
    for fname in sorted(os.listdir(profiles_dir)):
        if fname.endswith(".json"):
            with open(os.path.join(profiles_dir, fname), "r", encoding="utf-8") as f:
                profiles.append(json.load(f))

    # 2. Load frozen jobs
    jobs = []
    with open(os.path.join(base_dir, "jobs.jsonl"), "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                jobs.append(json.loads(line))

    # 3. Load labels (honest fallback: human-verified -> synthetic heuristic)
    labels = {}
    label_file = os.path.join(base_dir, "labels_human.csv")
    if not os.path.exists(label_file):
        label_file = os.path.join(base_dir, "labels_synthetic.csv")
    if not os.path.exists(label_file):
        label_file = os.path.join(base_dir, "labels.csv")

    with open(label_file, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            raw_val = row.get("label") if "label" in row else row.get("human_label")
            if raw_val is not None and str(raw_val).strip() != "":
                try:
                    labels[(row["profile_id"], row["job_id"])] = int(raw_val)
                except ValueError:
                    continue

    return profiles, jobs, labels


def compute_random_baseline(
    profiles: List[Dict[str, Any]],
    jobs: List[Dict[str, Any]],
    labels: Dict[Tuple[str, str], int],
    trials: int = 10,
    seed: int = 42,
) -> Dict[str, float]:
    """Computes expected performance of a uniform random ranker baseline across trials."""
    rng = random.Random(seed)
    ndcg_list, p5_list, mrr_list = [], [], []

    for _ in range(trials):
        t_ndcg, t_p5, t_mrr = [], [], []
        for profile in profiles:
            pid = profile.get("id") or profile.get("name")
            shuffled_jobs = list(jobs)
            rng.shuffle(shuffled_jobs)

            ranked_labels = [labels.get((pid, j["job_id"]), 0) for j in shuffled_jobs]
            ideal_labels = [labels.get((pid, j["job_id"]), 0) for j in jobs]

            t_ndcg.append(compute_ndcg_at_k(ranked_labels, ideal_labels, k=10))
            t_p5.append(compute_precision_at_k(ranked_labels, k=5))
            t_mrr.append(compute_mrr(ranked_labels))

        ndcg_list.append(sum(t_ndcg) / len(t_ndcg) if t_ndcg else 0.0)
        p5_list.append(sum(t_p5) / len(t_p5) if t_p5 else 0.0)
        mrr_list.append(sum(t_mrr) / len(t_mrr) if t_mrr else 0.0)

    return {
        "ndcg_10": round(sum(ndcg_list) / len(ndcg_list), 4),
        "precision_5": round(sum(p5_list) / len(p5_list), 4),
        "mrr": round(sum(mrr_list) / len(mrr_list), 4),
    }


def evaluate(profiles=None, jobs=None, labels=None) -> Dict[str, Any]:
    """Runs evaluation and computes macro-averaged metrics across all test profiles."""
    if profiles is None or jobs is None or labels is None:
        profiles, jobs, labels = load_dataset()

    profile_results = []
    ndcg_list = []
    p5_list = []
    mrr_list = []

    for profile in profiles:
        pid = profile.get("id") or profile.get("name")

        # Rank jobs with current matcher
        scored_jobs = batch_score(profile, [dict(j) for j in jobs])

        ranked_labels = [labels.get((pid, j["job_id"]), 0) for j in scored_jobs]
        ideal_labels = [labels.get((pid, j["job_id"]), 0) for j in jobs]

        ndcg10 = compute_ndcg_at_k(ranked_labels, ideal_labels, k=10)
        p5 = compute_precision_at_k(ranked_labels, k=5)
        mrr_val = compute_mrr(ranked_labels)

        ndcg_list.append(ndcg10)
        p5_list.append(p5)
        mrr_list.append(mrr_val)

        profile_results.append({
            "profile_id": pid,
            "name": profile.get("name"),
            "ndcg_10": round(ndcg10, 4),
            "precision_5": round(p5, 4),
            "mrr": round(mrr_val, 4),
        })

    macro_ndcg = sum(ndcg_list) / len(ndcg_list) if ndcg_list else 0.0
    macro_p5 = sum(p5_list) / len(p5_list) if p5_list else 0.0
    macro_mrr = sum(mrr_list) / len(mrr_list) if mrr_list else 0.0

    random_base = compute_random_baseline(profiles, jobs, labels)

    report = {
        "timestamp": datetime.now().isoformat(),
        "num_profiles": len(profiles),
        "num_jobs": len(jobs),
        "num_labels": len(labels),
        "label_source": "synthetic_heuristic",
        "metrics": {
            "ndcg_10": round(macro_ndcg, 4),
            "precision_5": round(macro_p5, 4),
            "mrr": round(macro_mrr, 4),
        },
        "random_baseline": random_base,
        "lift_over_random": {
            "ndcg_10_gain": round(macro_ndcg - random_base["ndcg_10"], 4),
            "precision_5_gain": round(macro_p5 - random_base["precision_5"], 4),
            "mrr_gain": round(macro_mrr - random_base["mrr"], 4),
        },
        "profiles": profile_results,
    }
    return report


def print_report_table(report: Dict[str, Any]) -> None:
    print("\n" + "=" * 65)
    print("           JOBSEARCHY MATCHER EVALUATION REPORT")
    print("=" * 65)
    print(f"Timestamp    : {report['timestamp']}")
    lbl_src = report.get('label_source', 'synthetic_heuristic')
    print(f"Profiles     : {report['num_profiles']} | Jobs: {report['num_jobs']} | Labels: {report['num_labels']} ({lbl_src})")
    print("-" * 65)
    print(f"{'Profile ID':<22} | {'NDCG@10':<9} | {'P@5':<7} | {'MRR':<7}")
    print("-" * 65)
    for p in report["profiles"]:
        print(f"{p['profile_id']:<22} | {p['ndcg_10']:<9.4f} | {p['precision_5']:<7.4f} | {p['mrr']:<7.4f}")
    print("-" * 65)
    m = report["metrics"]
    rb = report.get("random_baseline", {})
    lift = report.get("lift_over_random", {})
    print(f"{'MATCHER AVERAGE':<22} | {m['ndcg_10']:<9.4f} | {m['precision_5']:<7.4f} | {m['mrr']:<7.4f}")
    if rb:
        print(f"{'RANDOM BASELINE':<22} | {rb.get('ndcg_10', 0.0):<9.4f} | {rb.get('precision_5', 0.0):<7.4f} | {rb.get('mrr', 0.0):<7.4f}")
        print(f"{'LIFT OVER RANDOM':<22} | {lift.get('ndcg_10_gain', 0.0):<+9.4f} | {lift.get('precision_5_gain', 0.0):<+7.4f} | {lift.get('mrr_gain', 0.0):<+7.4f}")
    print("=" * 65 + "\n")


def compare_reports(path_a: str, path_b: str) -> None:
    with open(path_a, "r", encoding="utf-8") as f:
        rep_a = json.load(f)
    with open(path_b, "r", encoding="utf-8") as f:
        rep_b = json.load(f)

    ma = rep_a["metrics"]
    mb = rep_b["metrics"]

    d_ndcg = mb["ndcg_10"] - ma["ndcg_10"]
    d_p5 = mb["precision_5"] - ma["precision_5"]
    d_mrr = mb["mrr"] - ma["mrr"]

    print("\n" + "=" * 55)
    print(f"EVALUATION COMPARISON: {os.path.basename(path_a)} vs {os.path.basename(path_b)}")
    print("=" * 55)
    print(f"{'Metric':<15} | {'Baseline':<9} | {'Candidate':<9} | {'Delta':<8}")
    print("-" * 55)
    print(f"{'NDCG@10':<15} | {ma['ndcg_10']:<9.4f} | {mb['ndcg_10']:<9.4f} | {d_ndcg:+8.4f}")
    print(f"{'Precision@5':<15} | {ma['precision_5']:<9.4f} | {mb['precision_5']:<9.4f} | {d_p5:+8.4f}")
    print(f"{'MRR':<15} | {ma['mrr']:<9.4f} | {mb['mrr']:<9.4f} | {d_mrr:+8.4f}")
    print("=" * 55 + "\n")


def main():
    parser = argparse.ArgumentParser(description="Searchy Matcher Evaluation Harness")
    parser.add_argument("--compare", nargs=2, metavar=("REPORT_A", "REPORT_B"), help="Compare two report JSON files")
    parser.add_argument("--save", action="store_true", default=True, help="Save JSON report to evals/reports/")
    args = parser.parse_args()

    if args.compare:
        compare_reports(args.compare[0], args.compare[1])
        return

    report = evaluate()
    print_report_table(report)

    if args.save:
        reports_dir = os.path.join(os.path.dirname(__file__), "reports")
        os.makedirs(reports_dir, exist_ok=True)
        ts_slug = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_file = os.path.join(reports_dir, f"eval_report_{ts_slug}.json")
        with open(report_file, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"Report saved to: {report_file}")


if __name__ == "__main__":
    main()
