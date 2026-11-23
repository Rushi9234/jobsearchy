"""
tests/test_phase8_validator_and_edge_cases.py
Unit tests verifying Resume Gatekeeper, Quality Validator, Domain Classifier,
and Edge Case handling.
"""

import pytest
import io
import os
from unittest.mock import patch
from utils.resume_validator import (
    validate_resume_document,
    sanitize_candidate_name,
    classify_resume_domain,
)
import web_portal


class TestPhase8ValidatorAndEdgeCases:

    def test_empty_or_too_short_document_rejected(self):
        res = validate_resume_document("John Doe")
        assert res["is_valid"] is False
        assert "too short" in res["error_message"].lower()

    def test_invoice_document_rejected(self):
        invoice_text = """
        TAX INVOICE
        Bill to: Acme Corp
        Invoice Number: INV-98124
        Invoice Date: 2026-11-20
        Payment Terms: Net 30
        Remit to: payments@cloudservices.com
        Description: Cloud Server Hosting Fee
        Amount Due: $450.00
        Subtotal: $450.00
        Total Due: $450.00
        GSTIN: 27AAAAA0000A1Z5
        """
        res = validate_resume_document(invoice_text)
        assert res["is_valid"] is False
        assert "invoice" in res["error_message"].lower()

    def test_grocery_list_rejected(self):
        grocery_text = """
        Weekly Grocery List
        Fresh produce:
        2 tablespoons of olive oil
        3 cups of sugar
        5 cartons of almond milk
        Supermarket run at 5 PM
        Recipe instructions: bake at 350 degrees
        """
        res = validate_resume_document(grocery_text)
        assert res["is_valid"] is False

    def test_fake_cloud_notes_rejected(self):
        # Similar to the user's test file that previously got accepted
        notes_text = """
        Risk Entirely.
        below uses free tiers only
        What to build: RSI/EMA/ATR...
        api colab embedded fastapi html llm pandas pytest python rag railway redis render requests scikit-learn shap sqlite transformers xgboost
        The system relies on Render free tier memory limits and Turso serverless databases.
        Make sure the scrapers handle Unstop, Devfolio, and HackerEarth properly without exceeding quota.
        """
        res = validate_resume_document(notes_text)
        assert res["is_valid"] is False
        assert "missing" in res["error_message"].lower()

    def test_name_sanitizer(self):
        assert sanitize_candidate_name("Risk Entirely.") == "Candidate"
        assert sanitize_candidate_name("INVOICE SUMMARY") == "Candidate"
        assert sanitize_candidate_name("Quickly Building") == "Candidate"
        assert sanitize_candidate_name("Rushikesh B. Kedar") == "Rushikesh B. Kedar"
        assert sanitize_candidate_name("Aarav Mehta") == "Aarav Mehta"
        assert sanitize_candidate_name("SingleWord") == "Candidate"
        # Email fallback
        assert sanitize_candidate_name("Risk Entirely.", email="rushi.kedar@gmail.com") == "Rushi Kedar"

    def test_valid_tech_resume(self):
        resume_text = """
        Aarav Mehta
        aarav.mehta@example.com | +91 9876543210
        github.com/aaravmehta | linkedin.com/in/aaravmehta

        Education:
        B.Tech in Computer Science and Engineering
        Vellore Institute of Technology, CGPA: 8.9 (2022 - 2026)

        Technical Skills:
        Languages & Frameworks: Python, JavaScript, TypeScript, React, Node.js, FastAPI
        Databases & Tools: PostgreSQL, Redis, Docker, Git

        Experience:
        Full Stack Intern at Alpha Tech (June 2025 - August 2025)
        - Developed real-time dashboard using React and FastAPI.
        - Optimized database queries reducing latency by 40%.

        Projects:
        AI Resume Parser: Built automated extraction tool using NLP and vector embeddings.
        """
        res = validate_resume_document(resume_text)
        assert res["is_valid"] is True
        assert res["completeness_score"] >= 80
        assert res["domain"]["is_tech_software"] is True
        assert res["domain"]["domain_key"] in ["cs_it", "ai_data"]

    def test_civil_engineering_resume_domain_and_guidance(self):
        civil_text = """
        Pooja Deshmukh
        pooja.civil@example.com | +91 9123456789
        linkedin.com/in/poojadeshmukh

        Education:
        Bachelor of Engineering in Civil Engineering
        College of Engineering Pune (COEP), CGPA: 8.5 (2022 - 2026)

        Core Competencies & Skills:
        AutoCAD, Revit, STAAD Pro, Surveying, Structural Analysis, Total Station, Concrete Technology

        Academic Projects:
        Earthquake Resistant Design of Multi-Storey RCC Structure using STAAD Pro.
        Highway Alignment & Pavement Design using Total Station Surveying.
        """
        res = validate_resume_document(civil_text)
        assert res["is_valid"] is True
        assert res["domain"]["domain_key"] == "civil"
        assert res["domain"]["is_tech_software"] is False
        assert "Civil" in res["domain"]["domain_name"]
        assert "Govt" in res["domain"]["guidance"] or "PMIS" in res["domain"]["guidance"]

    def test_upload_api_rejects_invalid_file(self):
        client = web_portal.app.test_client()
        # Uploading valid PDF magic bytes but non-resume grocery/notes content
        invalid_file = (io.BytesIO(b"%PDF-1.4\nRisk Entirely.\nbelow uses free tiers only\nnot a resume"), "notes.pdf")
        with patch.dict(os.environ, {"ADMIN_TOKEN": "test-token"}):
            r = client.post(
                "/api/upload-resume",
                data={"resume": invalid_file},
                content_type="multipart/form-data",
                headers={"X-Admin-Token": "test-token"}
            )
            assert r.status_code == 400
            data = r.get_json()
            assert "error" in data
            assert data.get("code") == "INVALID_RESUME"

    def test_mechanical_student_with_aws_and_data_analytics_cross_disciplinary(self):
        mech_cross_text = """
        Rohan Shinde
        rohan.shinde@example.com | +91 9988776655
        linkedin.com/in/rohanshinde | github.com/rohanshinde

        Education:
        B.Tech in Mechanical Engineering
        Pune Institute of Engineering and Technology, CGPA: 8.2 (2022 - 2026)

        Technical Skills & Certifications:
        Data Analytics & Cloud: Python, SQL, Power BI, AWS Certified Cloud Practitioner, Pandas, Excel
        Engineering Tools: AutoCAD, SolidWorks, MATLAB

        Projects:
        - Predictive Maintenance of Industrial Pumps: Implemented ML classification in Python and SQL to predict motor failures.
        - Sales Performance Dashboard: Built real-time Power BI dashboard connected to AWS cloud storage.

        Certifications:
        AWS Certified Cloud Practitioner (Amazon Web Services, 2025)
        Complete Data Analytics Bootcamp (Python, SQL, Power BI)
        """
        res = validate_resume_document(mech_cross_text)
        assert res["is_valid"] is True
        domain = res["domain"]
        assert domain["domain_key"] == "mechanical"
        # Must be recognized as cross-disciplinary career transition
        assert domain["is_cross_disciplinary"] is True
        assert domain["is_tech_software"] is True
        assert "Data" in domain["domain_name"] or "Cloud" in domain["domain_name"]
        assert "Cross-Disciplinary Profile Detected" in domain["guidance"]
        # Recommended keywords must prioritize their acquired technical tracks
        assert any(k in ["aws", "power bi", "data analyst", "sql", "python"] for k in domain["recommended_keywords"])

    def test_main_get_active_keywords_dynamic_injection(self):
        from main import get_active_keywords, SCRAPE_KEYWORDS

        sample_profile = {
            "name": "Rohan Shinde",
            "domain": "mechanical",
            "is_cross_disciplinary": True,
            "recommended_keywords": ["data analyst", "power bi", "aws", "sql"],
            "skills": ["python", "power bi", "aws", "solidworks", "sql", "pandas"],
            "summary": {
                "all_skills": ["python", "power bi", "aws", "solidworks", "sql", "pandas"]
            }
        }
        active_kws = get_active_keywords(sample_profile, SCRAPE_KEYWORDS)
        
        # Verify candidate's specific skills appear at top priority
        assert "data analyst" in active_kws[:6]
        assert "power bi" in active_kws[:6]
        assert "aws" in active_kws[:6]
        assert "sql" in active_kws[:6]
        # Length bounded to prevent scraper overload
        assert len(active_kws) <= 20
        # No duplicates
        assert len(active_kws) == len(set(active_kws))

    def test_b9_requirements_contains_python_docx(self):
        with open("requirements.txt", "r", encoding="utf-8") as f:
            reqs = f.read().lower()
        assert "python-docx" in reqs

    def test_b9_upload_doc_legacy_rejected_with_informative_message(self):
        client = web_portal.app.test_client()
        doc_file = (io.BytesIO(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"), "resume.doc")
        with patch.dict(os.environ, {"ADMIN_TOKEN": "test-token"}):
            r = client.post(
                "/api/upload-resume",
                data={"resume": doc_file},
                content_type="multipart/form-data",
                headers={"X-Admin-Token": "test-token"}
            )
            assert r.status_code == 400
            data = r.get_json()
            assert "doc" in data.get("error", "").lower()
            assert "convert" in data.get("error", "").lower()

    def test_b9_upload_docx_magic_bytes_validation(self):
        client = web_portal.app.test_client()
        # Invalid docx (not starting with PK\x03\x04)
        corrupted_docx = (io.BytesIO(b"random text not a zip"), "resume.docx")
        with patch.dict(os.environ, {"ADMIN_TOKEN": "test-token"}):
            r = client.post(
                "/api/upload-resume",
                data={"resume": corrupted_docx},
                content_type="multipart/form-data",
                headers={"X-Admin-Token": "test-token"}
            )
            assert r.status_code == 400
            data = r.get_json()
            assert "docx" in data.get("error", "").lower()

    def test_d2_rust_kubernetes_dynamic_keywords_without_hardcoded_skills(self):
        from utils.keywords import build_keywords
        rust_profile = {
            "skills": ["rust", "kubernetes", "tokio", "actix", "docker", "helm"],
            "summary": {"all_skills": ["rust", "kubernetes", "tokio", "actix", "docker", "helm"]}
        }
        kws = build_keywords(rust_profile, max_keywords=10)
        assert "rust" in kws
        assert "kubernetes" in kws
        assert "docker" in kws
        assert "econometrics" not in kws
        assert "quantitative research" not in kws


