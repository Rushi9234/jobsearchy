"""
evals/setup_eval_data.py — Prepares frozen test data, profiles, and labelled dataset for M2 evaluation harness.
"""

import sqlite3
import json
import csv
import os

def setup():
    os.makedirs("evals/profiles", exist_ok=True)
    os.makedirs("evals/reports", exist_ok=True)

    # 1. 4 diverse benchmark candidate profiles
    p_rushikesh = {
        "id": "profile_rushikesh",
        "name": "Rushikesh",
        "education": [{"degree": "B.Tech", "institution": "Engineering College"}],
        "skills": ["python", "econometrics", "data science", "statistics", "sql", "machine learning", "pandas", "numpy", "xgboost"],
        "summary": {"all_skills": ["python", "econometrics", "data science", "statistics", "sql", "machine learning", "pandas", "numpy", "xgboost"]}
    }
    p_backend = {
        "id": "profile_backend",
        "name": "Alex Backend",
        "education": [{"degree": "B.Tech", "institution": "Institute of Tech"}],
        "skills": ["python", "golang", "fastapi", "docker", "postgresql", "redis", "microservices", "rest api", "git"],
        "summary": {"all_skills": ["python", "golang", "fastapi", "docker", "postgresql", "redis", "microservices", "rest api", "git"]}
    }
    p_analyst = {
        "id": "profile_analyst",
        "name": "Priya Analyst",
        "education": [{"degree": "BSc", "institution": "City College"}],
        "skills": ["sql", "excel", "power bi", "tableau", "python", "eda", "data analysis", "business intelligence"],
        "summary": {"all_skills": ["sql", "excel", "power bi", "tableau", "python", "eda", "data analysis", "business intelligence"]}
    }
    p_civil = {
        "id": "profile_civil",
        "name": "Rohan Civil",
        "education": [{"degree": "B.E", "institution": "Engineering College"}],
        "skills": ["autocad", "civil 3d", "construction", "structural analysis", "site supervision", "staad pro"],
        "summary": {"all_skills": ["autocad", "civil 3d", "construction", "structural analysis", "site supervision", "staad pro"]}
    }

    with open("evals/profiles/profile_rushikesh.json", "w", encoding="utf-8") as f:
        json.dump(p_rushikesh, f, indent=2)
    with open("evals/profiles/profile_backend.json", "w", encoding="utf-8") as f:
        json.dump(p_backend, f, indent=2)
    with open("evals/profiles/profile_analyst.json", "w", encoding="utf-8") as f:
        json.dump(p_analyst, f, indent=2)
    with open("evals/profiles/profile_civil.json", "w", encoding="utf-8") as f:
        json.dump(p_civil, f, indent=2)

    # 2. Extract frozen snapshot of ~160 jobs from DB
    conn = sqlite3.connect("searchy.db")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("""
        SELECT id, job_id, source, title, company, location, duration, stipend, url, tags, description, match_score
        FROM jobs
        WHERE title IS NOT NULL AND length(title) > 3
        ORDER BY id ASC LIMIT 160
    """)
    rows = cur.fetchall()

    jobs = []
    for r in rows:
        j = dict(r)
        try:
            j["tags"] = json.loads(j["tags"]) if j.get("tags") else []
        except Exception:
            j["tags"] = []
        jobs.append(j)

    with open("evals/jobs.jsonl", "w", encoding="utf-8") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")

    # 3. Ground truth labels (profile_id, job_id, label)
    # 2 = great/strong fit, 1 = partial/okay, 0 = irrelevant/bad
    labels = []
    profiles = [p_rushikesh, p_backend, p_analyst, p_civil]

    for p in profiles:
        pid = p["id"]
        p_skills = set(p["skills"])
        for j in jobs:
            jid = j["job_id"]
            tags_str = " ".join(j.get("tags", [])) if isinstance(j.get("tags"), list) else str(j.get("tags", ""))
            text = f"{j.get('title', '')} {j.get('company', '')} {j.get('description', '')} {tags_str}".lower()
            matched_skills = [s for s in p_skills if s in text]

            if pid == "profile_rushikesh":
                if any(k in text for k in ["econometrics", "machine learning", "data science", "quantitative"]):
                    label = 2
                elif len(matched_skills) >= 2 or "python" in text:
                    label = 1
                else:
                    label = 0
            elif pid == "profile_backend":
                if any(k in text for k in ["backend", "fastapi", "golang", "docker", "postgresql", "microservices"]):
                    label = 2
                elif len(matched_skills) >= 2 or "software" in text or "developer" in text:
                    label = 1
                else:
                    label = 0
            elif pid == "profile_analyst":
                if any(k in text for k in ["data analyst", "power bi", "tableau", "business analyst", "analytics"]):
                    label = 2
                elif len(matched_skills) >= 2 or "sql" in text or "excel" in text:
                    label = 1
                else:
                    label = 0
            elif pid == "profile_civil":
                if any(k in text for k in ["civil", "autocad", "construction", "structural", "site"]):
                    label = 2
                elif "engineering" in text or "trainee" in text:
                    label = 1
                else:
                    label = 0

            labels.append((pid, jid, label))

    with open("evals/labels.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["profile_id", "job_id", "label"])
        writer.writerows(labels)

    print(f"Setup complete: 4 profiles, {len(jobs)} jobs in jobs.jsonl, {len(labels)} labels in labels.csv")

if __name__ == "__main__":
    setup()
