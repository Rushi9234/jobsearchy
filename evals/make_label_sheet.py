"""
evals/make_label_sheet.py — Generates a human evaluation labeling sheet.
Samples job pairs across benchmark candidate profiles and exports a clean CSV
ready for manual human annotation on an honest 3-point relevance scale:
  2 = High fit (strong title & core skill match, suitable seniority)
  1 = Moderate fit (adjacent domain, partial skill overlap, transferable)
  0 = Irrelevant (mismatched domain, senior role for fresher, spam)
"""

import os
import sys
import json
import csv
import random
from typing import Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from utils.matcher import batch_score


def generate_label_sheet(
    output_path: Optional[str] = None,
    samples_per_profile: int = 25,
    seed: int = 42,
) -> str:
    """
    Creates a CSV sheet for human annotators by sampling top-ranked, mid-ranked,
    and random jobs for each benchmark profile to avoid annotation bias.
    """
    random.seed(seed)
    output_path = output_path or os.path.join(BASE_DIR, "label_sheet.csv")

    profiles_dir = os.path.join(BASE_DIR, "profiles")
    profiles = []
    for fname in sorted(os.listdir(profiles_dir)):
        if fname.endswith(".json"):
            with open(os.path.join(profiles_dir, fname), "r", encoding="utf-8") as f:
                profiles.append(json.load(f))

    jobs = []
    with open(os.path.join(BASE_DIR, "jobs.jsonl"), "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                jobs.append(json.loads(line))

    rows = []
    for prof in profiles:
        pid = prof.get("id") or prof.get("name", "unknown")
        pname = prof.get("name", pid)

        # Rank jobs with matcher
        scored = batch_score(prof, [dict(j) for j in jobs])

        # Stratified sampling: top 10, middle 10, random 5
        top_slice = scored[:10]
        mid_idx = len(scored) // 2
        mid_slice = scored[max(0, mid_idx - 5): mid_idx + 5]
        remaining = [j for j in scored if j not in top_slice and j not in mid_slice]
        random_slice = random.sample(remaining, min(5, len(remaining))) if remaining else []

        selected = top_slice + mid_slice + random_slice
        # Dedup preserving order
        seen_ids = set()
        for j in selected:
            jid = j.get("job_id") or str(j.get("id", ""))
            if jid in seen_ids:
                continue
            seen_ids.add(jid)

            desc = (j.get("description") or "").replace("\n", " ")[:300]
            tags = ", ".join(j.get("tags", [])) if isinstance(j.get("tags"), list) else str(j.get("tags", ""))

            rows.append({
                "profile_id": pid,
                "profile_name": pname,
                "job_id": jid,
                "job_title": j.get("title", ""),
                "company": j.get("company", ""),
                "location": j.get("location", ""),
                "tags": tags,
                "description_snippet": desc,
                "matcher_score": round(float(j.get("match_score", 0.0)), 1),
                "human_label": "",  # To be filled by human: 0, 1, or 2
                "annotator_notes": "",
            })

    fieldnames = [
        "profile_id", "profile_name", "job_id", "job_title", "company",
        "location", "tags", "description_snippet", "matcher_score",
        "human_label", "annotator_notes"
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"[make_label_sheet] Generated {len(rows)} annotation rows across {len(profiles)} profiles at {output_path}")
    return output_path


if __name__ == "__main__":
    generate_label_sheet()
