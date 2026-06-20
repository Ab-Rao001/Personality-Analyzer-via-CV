import os
import io
import re
import json
import uuid
from datetime import datetime

from flask import Flask, request, jsonify, send_file, render_template
from werkzeug.utils import secure_filename
import logging
import traceback

import pandas as pd

# Prefer pypdf (modern) and fall back to PyPDF2 if needed
try:
    from pypdf import PdfReader  # modern package name
except Exception:
    try:
        from PyPDF2 import PdfReader  # legacy alias
    except Exception:
        PdfReader = None  # graceful degrade if PDFs can't be read

# MS Word (.docx)
import docx

# -----------------------------------------------------------------------------
# Optional, lightweight NLP with robust fallbacks (AI-free)
# -----------------------------------------------------------------------------
try:
    import nltk
    from nltk.corpus import stopwords as nltk_stopwords
    from nltk.stem import WordNetLemmatizer as NltkLemmatizer
except Exception:
    nltk = None
    nltk_stopwords = None
    NltkLemmatizer = None


def _build_stopwords() -> set:
    # Minimal built-in stopwords fallback
    builtin = {
        "the", "a", "an", "and", "or", "but", "if", "then", "than", "so",
        "of", "for", "on", "in", "to", "from", "by", "with", "as", "at",
        "this", "that", "these", "those", "is", "are", "was", "were", "be",
        "been", "being", "it", "its", "into", "out", "about", "over", "under",
        "up", "down", "not", "no", "nor", "too", "very", "can", "could",
        "should", "would", "will", "may", "might", "must", "do", "does", "did",
        "have", "has", "had", "i", "you", "he", "she", "we", "they", "them"
    }
    sw = set()
    if nltk_stopwords is not None:
        try:
            sw = set(nltk_stopwords.words("english"))
        except LookupError:
            try:
                if nltk is not None:
                    nltk.download("stopwords", quiet=True)
                    sw = set(nltk_stopwords.words("english"))
            except Exception:
                sw = builtin
        except Exception:
            sw = builtin
    else:
        sw = builtin
    return sw


class _SimpleLemmatizer:
    # Very small and safe rule-based fallback (AI-free)
    def lemmatize(self, w: str) -> str:
        if not w or len(w) < 4:
            return w
        for suf in ("ing", "ed", "ly", "es", "s"):
            if w.endswith(suf) and len(w) > len(suf) + 1:
                return w[: -len(suf)]
        return w


def _build_lemmatizer():
    # Try NLTK WordNetLemmatizer if available; otherwise a small fallback
    if NltkLemmatizer is not None:
        try:
            # Ensure wordnet resources when possible
            try:
                from nltk.corpus import wordnet  # noqa: F401
            except LookupError:
                if nltk is not None:
                    try:
                        nltk.download("wordnet", quiet=True)
                        nltk.download("omw-1.4", quiet=True)
                    except Exception:
                        pass
            return NltkLemmatizer()
        except Exception:
            return _SimpleLemmatizer()
    return _SimpleLemmatizer()


STOPWORDS = _build_stopwords()
LEMMATIZER = _build_lemmatizer()

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------
UPLOAD_FOLDER = "uploads"
HISTORY_FOLDER = "data/history"
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".csv", ".xlsx"}
MAX_CONTENT_LENGTH = 25 * 1024 * 1024  # 25 MB

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(HISTORY_FOLDER, exist_ok=True)

app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH

# Basic logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# Add simple CORS headers for convenience (development)
@app.after_request
def _add_cors_headers(response):
    response.headers.setdefault("Access-Control-Allow-Origin", "*")
    response.headers.setdefault("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
    response.headers.setdefault("Access-Control-Allow-Headers", "Content-Type")
    return response

# -----------------------------------------------------------------------------
# Job profiles and weights
# -----------------------------------------------------------------------------
JOB_PROFILES = {
    "project_manager": {
        "title": "Project Manager",
        "required_years": 3,
        "weights": {"skills": 0.30, "experience": 0.25, "certs": 0.15, "soft": 0.15, "personality": 0.15},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.7, 1.0), "E": (0.5, 1.0), "A": (0.6, 1.0), "N": (0.0, 0.5)},
        "skill_keywords": ["agile", "scrum", "kanban", "jira", "risk management", "budgeting", "stakeholder", "roadmap", "scope", "resource planning", "reporting", "communication plan"],
        "soft_keywords": ["leadership", "communication", "negotiation", "conflict resolution", "organization"],
        "cert_keywords": ["pmp", "prince2", "scrum master", "safe"],
    },
    "data_scientist": {
        "title": "Data Scientist",
        "required_years": 2,
        "weights": {"skills": 0.40, "experience": 0.25, "certs": 0.10, "soft": 0.10, "personality": 0.15},
        "ideal_big5": {"O": (0.6, 1.0), "C": (0.6, 1.0), "E": (0.2, 0.7), "A": (0.4, 1.0), "N": (0.0, 0.5)},
        "skill_keywords": ["python", "pandas", "numpy", "scikit-learn", "tensorflow", "pytorch", "sql", "statistics", "machine learning", "nlp", "deep learning", "mlops", "visualization", "matplotlib", "seaborn"],
        "soft_keywords": ["problem solving", "communication", "collaboration", "curiosity", "critical thinking", "leadership", "stakeholder"],
        "cert_keywords": ["aws machine learning", "google professional data engineer", "azure data scientist", "databricks", "coursera ml", "deeplearning.ai"],
    },
    "software_engineer": {
        "title": "Software Engineer",
        "required_years": 2,
        "weights": {"skills": 0.45, "experience": 0.25, "certs": 0.05, "soft": 0.10, "personality": 0.15},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.6, 1.0), "E": (0.3, 0.8), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["python", "java", "javascript", "typescript", "react", "node", "flask", "django", "spring", "rest", "graphql", "docker", "kubernetes", "git", "ci/cd", "aws", "gcp", "azure", "postgres", "mysql", "nosql"],
        "soft_keywords": ["ownership", "communication", "teamwork", "mentorship", "problem solving", "initiative"],
        "cert_keywords": ["aws developer", "azure developer", "google associate engineer", "oracle java"],
    },
    "frontend_developer": {
        "title": "Frontend Developer",
        "required_years": 1,
        "weights": {"skills": 0.45, "experience": 0.20, "certs": 0.05, "soft": 0.15, "personality": 0.15},
        "ideal_big5": {"O": (0.6, 1.0), "C": (0.5, 1.0), "E": (0.4, 1.0), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["javascript", "typescript", "react", "vue", "svelte", "css", "tailwind", "sass", "html", "webpack", "vite", "ui/ux", "accessibility", "aria", "testing-library", "cypress"],
        "soft_keywords": ["attention to detail", "communication", "collaboration", "user empathy", "problem solving"],
        "cert_keywords": ["meta frontend", "google mobile web specialist"],
    },
    "backend_developer": {
        "title": "Backend Developer",
        "required_years": 2,
        "weights": {"skills": 0.45, "experience": 0.25, "certs": 0.05, "soft": 0.10, "personality": 0.15},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.6, 1.0), "E": (0.2, 0.7), "A": (0.3, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["python", "java", "go", "c#", "node", "flask", "django", "fastapi", "spring", "grpc", "rest", "graphql", "postgres", "mysql", "mongodb", "redis", "kafka", "docker", "kubernetes", "aws", "gcp", "azure", "ci/cd"],
        "soft_keywords": ["ownership", "communication", "problem solving", "systems thinking"],
        "cert_keywords": ["aws developer", "gcp associate engineer", "azure developer"],
    },
    "hr_generalist": {
        "title": "HR Generalist",
        "required_years": 2,
        "weights": {"skills": 0.30, "experience": 0.20, "certs": 0.15, "soft": 0.20, "personality": 0.15},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.6, 1.0), "E": (0.5, 1.0), "A": (0.7, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["recruiting", "onboarding", "policy", "compliance", "payroll", "benefits", "employee relations", "hris", "people analytics"],
        "soft_keywords": ["communication", "empathy", "conflict resolution", "confidentiality", "organization"],
        "cert_keywords": ["shrm-cp", "shrm-scp", "phr", "sphr"],
    },
    # Domain alias
    "hr": {
        "title": "HR",
        "required_years": 2,
        "weights": {"skills": 0.30, "experience": 0.20, "certs": 0.15, "soft": 0.20, "personality": 0.15},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.6, 1.0), "E": (0.5, 1.0), "A": (0.7, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["recruitment", "talent acquisition", "employee relations", "hr policies", "payroll", "benefits", "hris", "performance management", "training", "onboarding"],
        "soft_keywords": ["communication", "empathy", "conflict resolution", "confidentiality", "organization"],
        "cert_keywords": ["shrm-cp", "phr", "sphr", "cipd"],
    },
    "designer": {
        "title": "Designer",
        "required_years": 1,
        "weights": {"skills": 0.40, "experience": 0.20, "certs": 0.05, "soft": 0.20, "personality": 0.15},
        "ideal_big5": {"O": (0.7, 1.0), "C": (0.5, 1.0), "E": (0.3, 1.0), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["ui", "ux", "wireframes", "prototyping", "figma", "adobe xd", "illustrator", "photoshop", "branding", "design systems", "accessibility"],
        "soft_keywords": ["creativity", "user empathy", "communication", "collaboration", "attention to detail"],
        "cert_keywords": ["nielsen norman", "google ux", "adobe certified professional"],
    },
    "information_technology": {
        "title": "Information Technology",
        "required_years": 2,
        "weights": {"skills": 0.45, "experience": 0.25, "certs": 0.10, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.6, 1.0), "E": (0.2, 0.8), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["it support", "networking", "linux", "windows server", "active directory", "devops", "cloud", "aws", "azure", "gcp", "security", "scripting", "bash", "powershell"],
        "soft_keywords": ["communication", "problem solving", "ownership", "documentation"],
        "cert_keywords": ["comptia a+", "network+", "security+", "aws cloud practitioner", "azure fundamentals", "ccna"],
    },
    "teacher": {
        "title": "Teacher",
        "required_years": 2,
        "weights": {"skills": 0.30, "experience": 0.25, "certs": 0.15, "soft": 0.20, "personality": 0.10},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.6, 1.0), "E": (0.5, 1.0), "A": (0.7, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["lesson planning", "curriculum", "assessment", "classroom management", "pedagogy", "edtech", "differentiation", "subject matter"],
        "soft_keywords": ["communication", "patience", "empathy", "organization", "leadership"],
        "cert_keywords": ["teaching license", "pgce", "b.ed", "tesol", "celta"],
    },
    "advocate": {
        "title": "Advocate",
        "required_years": 3,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.15, "soft": 0.15, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.7, 1.0), "E": (0.4, 1.0), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["litigation", "contract drafting", "legal research", "case law", "compliance", "corporate law", "civil", "criminal", "intellectual property"],
        "soft_keywords": ["negotiation", "advocacy", "communication", "analysis", "ethics"],
        "cert_keywords": ["bar council", "llb", "llm"],
    },
    "business_development": {
        "title": "Business Development",
        "required_years": 2,
        "weights": {"skills": 0.30, "experience": 0.25, "certs": 0.10, "soft": 0.25, "personality": 0.10},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.5, 1.0), "E": (0.6, 1.0), "A": (0.5, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["pipeline", "prospecting", "crm", "salesforce", "partnerships", "lead generation", "market research", "pricing", "go-to-market"],
        "soft_keywords": ["negotiation", "communication", "stakeholder management", "presentation", "relationship building"],
        "cert_keywords": ["hubspot inbound", "salesforce admin", "pragmatic marketing"],
    },
    "healthcare": {
        "title": "Healthcare",
        "required_years": 2,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.20, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.7, 1.0), "E": (0.3, 1.0), "A": (0.7, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["patient care", "clinical", "medical records", "emr", "ehr", "triage", "infection control", "hipaa", "pharmacy", "lab", "diagnostics"],
        "soft_keywords": ["empathy", "communication", "teamwork", "attention to detail"],
        "cert_keywords": ["rn", "mbbs", "mph", "bls", "acls"],
    },
    "fitness": {
        "title": "Fitness",
        "required_years": 1,
        "weights": {"skills": 0.35, "experience": 0.20, "certs": 0.25, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.5, 1.0), "E": (0.5, 1.0), "A": (0.6, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["personal training", "program design", "nutrition", "strength", "cardio", "group fitness", "injury prevention", "mobility"],
        "soft_keywords": ["motivation", "communication", "discipline", "customer service"],
        "cert_keywords": ["ace cpt", "nasm cpt", "csCS", "precision nutrition"],
    },
    "agriculture": {
        "title": "Agriculture",
        "required_years": 2,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.15, "soft": 0.15, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.6, 1.0), "E": (0.2, 0.8), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["crop management", "irrigation", "soil science", "fertilizer", "pesticides", "supply chain", "post-harvest", "agritech", "dairy", "horticulture"],
        "soft_keywords": ["problem solving", "organization", "communication", "fieldwork"],
        "cert_keywords": ["bsc agriculture", "msc agriculture", "icarg certifications"],
    },
    "bpo": {
        "title": "BPO",
        "required_years": 1,
        "weights": {"skills": 0.30, "experience": 0.20, "certs": 0.05, "soft": 0.35, "personality": 0.10},
        "ideal_big5": {"O": (0.3, 1.0), "C": (0.6, 1.0), "E": (0.5, 1.0), "A": (0.6, 1.0), "N": (0.0, 0.7)},
        "skill_keywords": ["customer support", "call center", "inbound", "outbound", "ticketing", "email support", "chat support", "sla", "kpi", "csat", "upselling"],
        "soft_keywords": ["communication", "empathy", "patience", "problem solving"],
        "cert_keywords": ["itil", "copc", "customer service"],
    },
    "sales": {
        "title": "Sales",
        "required_years": 1,
        "weights": {"skills": 0.30, "experience": 0.20, "certs": 0.05, "soft": 0.35, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.5, 1.0), "E": (0.6, 1.0), "A": (0.5, 1.0), "N": (0.0, 0.7)},
        "skill_keywords": ["prospecting", "crm", "negotiation", "closing", "forecasting", "demo", "quota", "pipeline", "territory", "b2b", "b2c"],
        "soft_keywords": ["communication", "resilience", "relationship building", "presentation"],
        "cert_keywords": ["meddic", "spin selling", "hubspot sales"],
    },
    "consultant": {
        "title": "Consultant",
        "required_years": 2,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.10, "soft": 0.20, "personality": 0.10},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.7, 1.0), "E": (0.4, 1.0), "A": (0.5, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["strategy", "analysis", "financial modeling", "requirements", "stakeholder", "workshops", "ppt", "excel", "process improvement"],
        "soft_keywords": ["communication", "structured thinking", "problem solving", "influence"],
        "cert_keywords": ["pmi-acp", "lean six sigma", "cbap"],
    },
    "digital_media": {
        "title": "Digital Media",
        "required_years": 1,
        "weights": {"skills": 0.35, "experience": 0.20, "certs": 0.15, "soft": 0.20, "personality": 0.10},
        "ideal_big5": {"O": (0.6, 1.0), "C": (0.5, 1.0), "E": (0.4, 1.0), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["seo", "sem", "google ads", "facebook ads", "content", "copywriting", "analytics", "ga4", "tag manager", "social media", "influencer"],
        "soft_keywords": ["creativity", "communication", "storytelling", "collaboration"],
        "cert_keywords": ["google analytics", "google ads", "meta blueprint", "hubspot content"],
    },
    "automobile": {
        "title": "Automobile",
        "required_years": 2,
        "weights": {"skills": 0.40, "experience": 0.25, "certs": 0.15, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.6, 1.0), "E": (0.2, 0.8), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["automotive", "vehicle dynamics", "nvh", "cad", "catia", "solidworks", "manufacturing", "quality control", "maintenance", "oem", "aftermarket"],
        "soft_keywords": ["problem solving", "teamwork", "documentation", "safety"],
        "cert_keywords": ["six sigma", "iats16949", "autocad"],
    },
    "chef": {
        "title": "Chef",
        "required_years": 2,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.15, "soft": 0.15, "personality": 0.10},
        "ideal_big5": {"O": (0.6, 1.0), "C": (0.6, 1.0), "E": (0.3, 1.0), "A": (0.4, 1.0), "N": (0.0, 0.7)},
        "skill_keywords": ["culinary", "menu", "food safety", "haccp", "prep", "plating", "inventory", "costing", "pastry", "grill", "garde manger"],
        "soft_keywords": ["attention to detail", "time management", "teamwork", "creativity"],
        "cert_keywords": ["servsafe", "culinary diploma", "haccp"],
    },
    "finance": {
        "title": "Finance",
        "required_years": 2,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.20, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.7, 1.0), "E": (0.2, 0.8), "A": (0.5, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["financial analysis", "budgeting", "forecasting", "valuation", "kpis", "variance analysis", "treasury", "audit", "tax"],
        "soft_keywords": ["attention to detail", "communication", "stakeholder management", "ethics"],
        "cert_keywords": ["cfa", "acca", "cpa", "cma"],
    },
    "apparel": {
        "title": "Apparel",
        "required_years": 1,
        "weights": {"skills": 0.35, "experience": 0.20, "certs": 0.10, "soft": 0.25, "personality": 0.10},
        "ideal_big5": {"O": (0.6, 1.0), "C": (0.5, 1.0), "E": (0.3, 1.0), "A": (0.5, 1.0), "N": (0.0, 0.7)},
        "skill_keywords": ["merchandising", "pattern", "garment", "fabric", "sourcing", "quality", "production", "sampling", "fit", "tech pack"],
        "soft_keywords": ["communication", "negotiation", "organization", "creativity"],
        "cert_keywords": ["fashion design", "textile certification", "lean apparel"],
    },
    "engineering": {
        "title": "Engineering",
        "required_years": 2,
        "weights": {"skills": 0.45, "experience": 0.25, "certs": 0.10, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.7, 1.0), "E": (0.2, 0.8), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["mechanical", "electrical", "civil", "cad", "simulation", "pdm", "quality", "manufacturing", "maintenance", "standards", "iso"],
        "soft_keywords": ["problem solving", "documentation", "teamwork", "safety"],
        "cert_keywords": ["pe license", "six sigma", "iso auditor"],
    },
    "accountant": {
        "title": "Accountant",
        "required_years": 2,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.20, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.8, 1.0), "E": (0.2, 0.8), "A": (0.5, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["bookkeeping", "general ledger", "ap", "ar", "reconciliation", "erp", "quickbooks", "sap", "tax", "audit", "financial statements"],
        "soft_keywords": ["attention to detail", "organization", "communication", "ethics"],
        "cert_keywords": ["acca", "cpa", "cma", "ca"],
    },
    "construction": {
        "title": "Construction",
        "required_years": 2,
        "weights": {"skills": 0.40, "experience": 0.25, "certs": 0.15, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.7, 1.0), "E": (0.4, 1.0), "A": (0.4, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["site management", "estimation", "billing", "boq", "safety", "autocad", "p6", "quality", "contracts", "procurement"],
        "soft_keywords": ["leadership", "communication", "organization", "safety"],
        "cert_keywords": ["nebosh", "osha", "pmp"],
    },
    "public_relations": {
        "title": "Public Relations",
        "required_years": 1,
        "weights": {"skills": 0.30, "experience": 0.20, "certs": 0.10, "soft": 0.30, "personality": 0.10},
        "ideal_big5": {"O": (0.5, 1.0), "C": (0.5, 1.0), "E": (0.6, 1.0), "A": (0.6, 1.0), "N": (0.0, 0.7)},
        "skill_keywords": ["media relations", "press release", "crisis", "events", "influencer", "copywriting", "brand", "reputation", "communications"],
        "soft_keywords": ["storytelling", "networking", "communication", "organization"],
        "cert_keywords": ["ipr", "cipr", "prsa"],
    },
    "banking": {
        "title": "Banking",
        "required_years": 2,
        "weights": {"skills": 0.35, "experience": 0.25, "certs": 0.20, "soft": 0.10, "personality": 0.10},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.7, 1.0), "E": (0.3, 1.0), "A": (0.6, 1.0), "N": (0.0, 0.6)},
        "skill_keywords": ["retail banking", "corporate banking", "loans", "kYC", "aml", "credit analysis", "risk", "operations", "core banking", "finacle", "temenos"],
        "soft_keywords": ["customer service", "communication", "compliance", "attention to detail"],
        "cert_keywords": ["cisa", "frm", "aml kyc", "ncfm"],
    },
    "arts": {
        "title": "Arts",
        "required_years": 1,
        "weights": {"skills": 0.35, "experience": 0.20, "certs": 0.05, "soft": 0.30, "personality": 0.10},
        "ideal_big5": {"O": (0.7, 1.0), "C": (0.4, 1.0), "E": (0.3, 1.0), "A": (0.4, 1.0), "N": (0.0, 0.7)},
        "skill_keywords": ["illustration", "painting", "sculpture", "animation", "storyboarding", "photography", "editing", "composition", "portfolio"],
        "soft_keywords": ["creativity", "communication", "collaboration", "time management"],
        "cert_keywords": ["fine arts degree", "animation cert", "adobe certified"],
    },
    "aviation": {
        "title": "Aviation",
        "required_years": 2,
        "weights": {"skills": 0.40, "experience": 0.25, "certs": 0.20, "soft": 0.10, "personality": 0.05},
        "ideal_big5": {"O": (0.4, 1.0), "C": (0.8, 1.0), "E": (0.3, 1.0), "A": (0.5, 1.0), "N": (0.0, 0.5)},
        "skill_keywords": ["flight operations", "ground handling", "airworthiness", "maintenance", "safety", "crew scheduling", "aerospace", "atc", "icao", "sms"],
        "soft_keywords": ["attention to detail", "communication", "teamwork", "safety"],
        "cert_keywords": ["easa", "faa a&p", "icao safety", "iata"],
    },
}

EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
PHONE_RE = re.compile(r"(\+?\d[\d\-\s()]{7,}\d)")
YEAR_RE = re.compile(r"(\d+)\s*(\+?\s*)?(years?|yrs?)", re.I)

EXCLUDE_NAME_WORDS = {
    "home", "remote", "address", "city", "country", "pakistan", "india", "bangladesh", "sri lanka", "nepal",
    "united states", "usa", "united kingdom", "uk", "canada", "australia", "saudi arabia", "uae", "dubai"
}
GENERIC_HEADER_WORDS = {
    "skill details", "skills", "professional summary", "summary", "objective", "resume",
    "curriculum vitae", "personal details"
}

# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def allowed_file(filename: str) -> bool:
    return os.path.splitext(filename)[1].lower() in ALLOWED_EXTENSIONS


def read_pdf(stream: io.BytesIO) -> str:
    if PdfReader is None:
        return ""
    try:
        reader = PdfReader(stream)
        texts = []
        for p in getattr(reader, "pages", []):
            try:
                txt = p.extract_text() or ""
                texts.append(txt)
            except Exception:
                continue
        return "\n".join(texts)
    except Exception:
        return ""


def read_docx(stream: io.BytesIO) -> str:
    try:
        d = docx.Document(stream)
        return "\n".join([p.text for p in d.paragraphs if p.text])
    except Exception:
        return ""


def load_any_dataset(path: str) -> list[dict]:
    ext = os.path.splitext(path)[1].lower()
    df = pd.read_csv(path) if ext == ".csv" else pd.read_excel(path)
    df.columns = [c.strip().lower() for c in df.columns]
    rows = []

    text_col = next((c for c in ["resume", "cv", "text", "content", "resume_text", "resumecontent", "resumetext"] if c in df.columns), None)
    name_col = next((c for c in ["name", "full_name", "fullname", "candidate", "applicant"] if c in df.columns), None)
    email_col = next((c for c in ["email", "e-mail", "email_address"] if c in df.columns), None)
    phone_col = next((c for c in ["phone", "mobile", "contact", "phone_number"] if c in df.columns), None)

    ocean_aliases = {
        "O": ["o", "openness", "big5_o", "big5_openness"],
        "C": ["c", "conscientiousness", "big5_c", "big5_conscientiousness"],
        "E": ["e", "extraversion", "extroversion", "big5_e", "big5_extraversion"],
        "A": ["a", "agreeableness", "big5_a", "big5_agreeableness"],
        "N": ["n", "neuroticism", "big5_n", "big5_neuroticism", "emotional_stability_inverse"],
    }

    def row_big5(row: dict) -> dict:
        out = {}
        for k, al in ocean_aliases.items():
            v = None
            for col in al:
                if col in row and pd.notna(row[col]):
                    v = row[col]
                    break
            if v is None:
                continue
            try:
                v = float(v)
                out[k] = v / 100.0 if v > 1.0 else v
            except Exception:
                pass
        return out

    for _, r in df.iterrows():
        entry = {}
        if text_col and pd.notna(r.get(text_col, None)):
            entry["text"] = str(r[text_col])
        if name_col and pd.notna(r.get(name_col, None)):
            entry["name"] = str(r[name_col])
        if email_col and pd.notna(r.get(email_col, None)):
            entry["email"] = str(r[email_col])
        if phone_col and pd.notna(r.get(phone_col, None)):
            entry["phone"] = str(r[phone_col])
        b5 = row_big5(r.to_dict())
        if b5:
            entry["big5"] = b5
        if entry:
            rows.append(entry)

    return rows

# Safe word-boundary matcher that also handles symbols (e.g., "c#", "c++")
def _phrase_in_text(text: str, phrase: str) -> bool:
    # Use non-alnum boundaries to approximate token boundaries around the phrase
    pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(phrase.lower())}(?![A-Za-z0-9])")
    return bool(pat.search(text or ""))


def normalize_text(t: str) -> str:
    t = (t or "").lower()
    tokens = re.findall(r"[a-zA-Z#+]+", t)
    lemmas = []
    for tok in tokens:
        if tok in STOPWORDS:
            continue
        try:
            lemmas.append(LEMMATIZER.lemmatize(tok))
        except Exception:
            lemmas.append(tok)
    return " ".join(lemmas)


def extract_experience_years(text: str) -> float:
    years = 0.0
    for m in YEAR_RE.finditer(text or ""):
        try:
            years = max(years, float(m.group(1)))
        except Exception:
            pass
    return years


def extract_contacts(text: str) -> dict:
    emails = EMAIL_RE.findall(text or "") or []
    phones = PHONE_RE.findall(text or "") or []
    return {"email": (emails[0] if emails else ""), "phone": (phones[0] if phones else "")}


def guess_name_from_email(email: str) -> str:
    if not email:
        return ""
    user = email.split("@")[0]
    parts = re.split(r"[._\-]+", user)
    parts = [p for p in parts if p and not p.isdigit()]
    if 1 <= len(parts) <= 3:
        return " ".join(p.capitalize() for p in parts)
    return ""


def extract_name(text: str, email_hint: str) -> str:
    # Explicit "Name: ..." patterns
    for line in (text or "").splitlines()[:30]:
        m = re.match(r"\s*name\s*[:\-]\s*(.+)$", line.strip(), flags=re.I)
        if m:
            cand = re.sub(r"[\(\)\[\],;]+", "", m.group(1)).strip()
            low = cand.lower()
            if cand and low not in EXCLUDE_NAME_WORDS and low not in GENERIC_HEADER_WORDS:
                return cand

    # First plausible header-like line
    for line in (text or "").splitlines()[:10]:
        s = re.sub(r"[\(\)•|]+", " ", line).strip()
        low = s.lower()
        if (
            not s
            or any(w in low for w in EXCLUDE_NAME_WORDS)
            or any(w in low for w in GENERIC_HEADER_WORDS)
        ):
            continue
        toks = s.split()
        if 2 <= len(toks) <= 4 and all(tok and tok[0].isalpha() for tok in toks):
            return s

    guess = guess_name_from_email(email_hint)
    return guess if guess else "Unknown"


def extract_interests(text: str) -> list[str]:
    lines = (text or "").splitlines()
    out = []
    for i, line in enumerate(lines):
        low = line.lower()
        if "interests" in low or "hobbies" in low:
            blob = " ".join(lines[i : i + 3])
            items = re.split(r"[•,;|/]", blob)
            items = [x.strip() for x in items if 2 <= len(x.strip()) <= 30]
            out.extend(items[:8])
            break
    # de-duplicate while preserving order
    seen = set()
    uniq = []
    for x in out:
        if x.lower() not in seen:
            uniq.append(x)
            seen.add(x.lower())
    return uniq[:8]


def match_keywords(norm_text: str, keywords: list[str]) -> float:
    if not keywords:
        return 0.0
    present = 0
    for kw in keywords:
        if _phrase_in_text(norm_text, kw.lower()):
            present += 1
    return present / len(keywords)


def count_certifications(norm_text: str, cert_keywords: list[str]) -> int:
    return sum(1 for kw in cert_keywords if _phrase_in_text(norm_text, kw.lower()))

# -----------------------------------------------------------------------------
# Personality alignment + inference + narrative (AI-free keyword heuristics)
# -----------------------------------------------------------------------------
def personality_alignment(big5: dict, ideal: dict) -> float:
    scores = []
    for trait, (low, high) in ideal.items():
        v = big5.get(trait)
        if v is None:
            continue
        if low <= v <= high:
            scores.append(1.0)
        else:
            dist = min(abs(v - low), abs(v - high))
            scores.append(max(0.0, 1.0 - dist))
    return float(sum(scores) / len(scores)) if scores else 0.0


INF_MAP = {
    "O": ["creative", "innovation", "research", "design", "curiosity", "learn", "novel", "prototype", "exploration", "ideation"],
    "C": ["organized", "detail", "deadline", "process", "quality", "documentation", "reliable", "responsible", "plan", "roadmap"],
    "E": ["presentation", "public speaking", "leadership", "networking", "client", "stakeholder", "sales", "facilitate", "workshop"],
    "A": ["teamwork", "collaboration", "empathy", "support", "mentoring", "coach", "cross-functional", "communication"],
    "N+": ["stress", "pressure", "anxiety", "conflict", "escalation"],
}


def infer_big5_from_text(norm_text: str) -> dict:
    base = {"O": 0.5, "C": 0.5, "E": 0.5, "A": 0.5, "N": 0.5}
    for k, kws in INF_MAP.items():
        if k == "N+":
            hits = sum(1 for w in kws if _phrase_in_text(norm_text, w))
            base["N"] = min(1.0, base["N"] + 0.1 * hits)
        else:
            hits = sum(1 for w in kws if _phrase_in_text(norm_text, w))
            base[k] = min(1.0, base[k] + 0.1 * hits)
    return {k: float(max(0.0, min(1.0, v))) for k, v in base.items()}


def personality_text(big5: dict) -> str:
    if not big5:
        return "Personality signals inferred from CV are limited; please attach an online test for a fuller profile."

    trait_desc = {
        "O": ("Openness", {
            "high": "highly creative, curious, and open to new experiences. Values innovation and unconventional approaches.",
            "mid": "balanced between traditional and new approaches. Moderately curious and creative.",
            "low": "practical and conventional. Prefers routine and concrete, familiar concepts."
        }),
        "C": ("Conscientiousness", {
            "high": "very organized, responsible, and detail-oriented. Strong work ethic and reliability.",
            "mid": "reasonably organized and reliable. Balances work with flexibility.",
            "low": "flexible and spontaneous. May prefer loose schedules and informal approaches."
        }),
        "E": ("Extraversion", {
            "high": "outgoing and energized by social interaction. Strong networking and public communication skills.",
            "mid": "adaptable in social situations. Balances group work with independent tasks.",
            "low": "reserved and comfortable working independently. Prefers focused, quiet environments."
        }),
        "A": ("Agreeableness", {
            "high": "very cooperative and empathetic. Excellent team player with strong interpersonal skills.",
            "mid": "generally cooperative while maintaining own position. Good balance in negotiations.",
            "low": "direct and straightforward. May prefer competition over cooperation."
        }),
        "N": ("Neuroticism", {
            "high": "sensitive to stress and may need structured support. Very detail-aware.",
            "mid": "moderate emotional responses. Generally stable under normal pressure.",
            "low": "calm and steady under pressure. Handles stress and changes well."
        })
    }

    def get_band_desc(trait, value):
        score = int(value * 100)
        name, descs = trait_desc[trait]
        if value >= 0.67:
            level = "high"
        elif value >= 0.33:
            level = "mid"
        else:
            level = "low"
        return f"{name} ({score}/100): {descs[level]}"

    descriptions = []
    for trait in ["O", "C", "E", "A", "N"]:
        if trait in big5:
            descriptions.append(get_band_desc(trait, big5[trait]))

    return "\n".join(descriptions)

# -----------------------------------------------------------------------------
# Scoring and overview
# -----------------------------------------------------------------------------
def compute_score(cv_text: str, profile: dict, big5: dict) -> dict:
    norm = normalize_text(cv_text or "")
    skill_score = match_keywords(norm, profile["skill_keywords"])
    soft_score = match_keywords(norm, profile["soft_keywords"])
    cert_count = count_certifications(norm, profile["cert_keywords"])
    exp_years = extract_experience_years(cv_text or "")
    exp_goal = max(1, profile["required_years"])
    exp_score = min(1.0, exp_years / exp_goal)
    cert_score = min(1.0, cert_count / max(1, len(profile["cert_keywords"]) * 0.5))
    pers_score = personality_alignment(big5 or {}, profile["ideal_big5"])

    # Calculate total personality score (average of Big 5 scores)
    total_personality = 0
    num_traits = 0
    if big5:
        for trait in ["O", "C", "E", "A", "N"]:
            if trait in big5:
                total_personality += big5[trait]
                num_traits += 1
    total_personality = (total_personality / num_traits * 100) if num_traits > 0 else 0

    w = profile["weights"]
    final = (
        w["skills"] * skill_score
        + w["experience"] * exp_score
        + w["certs"] * cert_score
        + w["soft"] * soft_score
        + w["personality"] * pers_score
    )
    return {
        "skill_score": round(skill_score, 3),
        "experience_years": exp_years,
        "experience_score": round(exp_score, 3),
        "certifications_found": cert_count,
        "certifications_score": round(cert_score, 3),
        "soft_skills_score": round(soft_score, 3),
        "personality_score": round(pers_score, 3),
        "total_personality": round(total_personality, 1),  # Round to 1 decimal place
        "final_score": round(final, 4),
    }


def overview_text(cand: dict, profile: dict) -> str:
    skills = ", ".join((cand.get("skills_matched") or [])[:5]) or "no direct matches"
    soft = ", ".join((cand.get("soft_skills_matched") or [])[:3]) or "limited soft‑skill signals"
    yrs = cand.get("experience_years", 0)
    return f"Matched skills: {skills}. Soft skills: {soft}. Experience approx {int(yrs)} years; certifications found {cand.get('certifications_found', 0)}."

# -----------------------------------------------------------------------------
# Routes
# -----------------------------------------------------------------------------
@app.route("/", methods=["GET"])
def index():
    # If no template is provided, return JSON to avoid 500s
    try:
        jobs = {k: v["title"] for k, v in JOB_PROFILES.items()}
        return render_template("index.html", jobs=jobs)
    except Exception:
        jobs = {k: v["title"] for k, v in JOB_PROFILES.items()}
        return jsonify({"jobs": jobs})


@app.route("/analyze", methods=["POST"])
def analyze():
    try:
        job_id = request.form.get("job_id")
        if job_id not in JOB_PROFILES:
            return jsonify({"error": "Invalid job profile"}), 400
        profile = JOB_PROFILES[job_id]

        files = request.files.getlist("files")
        if not files:
            return jsonify({"error": "No files uploaded"}), 400

        dataset_paths = []
        cv_file_paths = []
        for f in files:
            if not f or f.filename == "":
                continue
            if not allowed_file(f.filename):
                continue
            filename = secure_filename(f.filename)
            path = os.path.join(UPLOAD_FOLDER, f"{uuid.uuid4().hex}_{filename}")
            f.save(path)
            ext = os.path.splitext(path)[1].lower()
            if ext in (".csv", ".xlsx"):
                dataset_paths.append(path)
            else:
                cv_file_paths.append(path)

        # Read datasets (resume corpus and/or personality tests)
        dataset_candidates = []
        for path in dataset_paths:
            try:
                dataset_candidates.extend(load_any_dataset(path))
            except Exception:
                logger.warning("Failed to load dataset: %s", path)
                continue

        # Personality index from dataset rows
        personality_index = {}
        for row in dataset_candidates:
            key = (row.get("email") or row.get("phone") or row.get("name") or "").strip().lower()
            if key and row.get("big5"):
                personality_index[key] = row["big5"]

        # Parse optional personality test provided by the user (Big5 values 0..1)
        personality_test = None
        try:
            pt_raw = request.form.get("personality_test")
            if pt_raw:
                pt_obj = json.loads(pt_raw)
                # ensure keys mapped and floats 0..1
                personality_test = {k: float(pt_obj.get(k, 0.0)) for k in ["O", "C", "E", "A", "N"]}
        except Exception:
            personality_test = None

        # Resume rows in dataset
        dataset_resume_rows = [r for r in dataset_candidates if r.get("text")]

        # Collect candidates from uploaded CVs
        candidates_raw = []
        for path in cv_file_paths:
            ext = os.path.splitext(path)[1].lower()
            text = ""
            try:
                if ext == ".pdf":
                    with open(path, "rb") as fh:
                        text = read_pdf(fh)
                elif ext == ".docx":
                    with open(path, "rb") as fh:
                        text = read_docx(fh)
            except Exception:
                logger.warning("Failed to read CV: %s", path)
                text = ""
            contacts = extract_contacts(text)
            name = extract_name(text, contacts.get("email", ""))
            candidates_raw.append(
                {"text": text, "name": name, "email": contacts.get("email", ""), "phone": contacts.get("phone", "")}
            )

        # Add candidates from dataset rows
        for idx, r in enumerate(dataset_resume_rows, start=1):
            text = r.get("text", "")
            contacts = {"email": r.get("email", ""), "phone": r.get("phone", "")}
            name = r.get("name") or extract_name(text, contacts["email"]) or f"Candidate #{idx}"
            if name.lower() in GENERIC_HEADER_WORDS or name.lower() in EXCLUDE_NAME_WORDS:
                name = f"Candidate #{idx}"
            candidates_raw.append({"text": text, "name": name, **contacts})

        # Score
        results = []
        for i, c in enumerate(candidates_raw, start=1):
            text = c.get("text", "")
            contacts = {"email": c.get("email", ""), "phone": c.get("phone", "")}
            name = c.get("name") or extract_name(text, contacts["email"]) or f"Candidate #{i}"
            interests = extract_interests(text)
            norm = normalize_text(text)

            # Join or infer personality
            inferred_big5 = None
            for key in [contacts["email"], contacts["phone"], name]:
                k = (key or "").strip().lower()
                if k and k in personality_index:
                    inferred_big5 = personality_index[k]
                    break
            if inferred_big5 is None:
                inferred_big5 = infer_big5_from_text(norm)

            # Combine with user-provided personality_test if available
            overall_big5 = {}
            if personality_test:
                for trait in ["O", "C", "E", "A", "N"]:
                    v_inf = float(inferred_big5.get(trait, 0.0)) if inferred_big5 else 0.0
                    v_test = float(personality_test.get(trait, 0.0))
                    # simple average of inferred and test
                    overall_big5[trait] = round((v_inf + v_test) / 2.0, 3)
            else:
                overall_big5 = {k: float(v) for k, v in (inferred_big5 or {}).items()}

            scores = compute_score(text, profile, overall_big5)
            matched_skills = [kw for kw in profile["skill_keywords"] if _phrase_in_text(norm, kw.lower())]
            matched_soft = [kw for kw in profile["soft_keywords"] if _phrase_in_text(norm, kw.lower())]

            card = {
                "name": name,
                "email": contacts["email"],
                "phone": contacts["phone"],
                "interests": interests,
                "skills_matched": matched_skills,
                "soft_skills_matched": matched_soft,
                "inferred_big5": inferred_big5 or {},
                "test_big5": personality_test or {},
                "big5": overall_big5 or {},
                "personality_text": personality_text(overall_big5 or {}),
                **scores,
            }
            card["overview"] = overview_text(card, profile)
            results.append(card)

        results.sort(key=lambda r: r["final_score"], reverse=True)
        top10 = results[:10]

        # Persist history
        ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        hist_id = f"{job_id}_{ts}_{uuid.uuid4().hex[:6]}"
        payload = {
            "history_id": hist_id,
            "timestamp_utc": ts,
            "job_id": job_id,
            "job_title": profile["title"],
            "results": results,
        }
        try:
            with open(os.path.join(HISTORY_FOLDER, f"{hist_id}.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except Exception:
            logger.warning("Failed to persist history: %s", hist_id)

        # Index CSV
        index_csv = os.path.join(HISTORY_FOLDER, "index.csv")
        row = pd.DataFrame(
            [
                {
                    "history_id": hist_id,
                    "timestamp_utc": ts,
                    "job_id": job_id,
                    "job_title": profile["title"],
                    "total_candidates": len(results),
                }
            ]
        )
        try:
            if os.path.exists(index_csv):
                row.to_csv(index_csv, mode="a", header=False, index=False)
            else:
                row.to_csv(index_csv, index=False)
        except Exception:
            logger.warning("Failed to write index CSV")

        return jsonify(
            {
                "history_id": hist_id,
                "job_title": profile["title"],
                "total_candidates": len(results),
                "top10": top10,
                "all": results,
            }
        )
    except Exception as exc:
        logger.exception("Unhandled exception in /analyze")
        tb = traceback.format_exc()
        # Return limited error info; include backtrace when running in debug for dev clarity
        return (
            jsonify({"error": "Internal server error", "details": (tb if app.debug else str(exc))}),
            500,
        )


@app.route("/history", methods=["GET"])
def history():
    index_csv = os.path.join(HISTORY_FOLDER, "index.csv")
    if not os.path.exists(index_csv):
        return jsonify({"history": []})
    df = pd.read_csv(index_csv)
    hist = df.sort_values("timestamp_utc", ascending=False).to_dict(orient="records")
    return jsonify({"history": hist})


@app.route("/download/<history_id>.csv", methods=["GET"])
def download(history_id):
    hist_path = os.path.join(HISTORY_FOLDER, f"{secure_filename(history_id)}.json")
    if not os.path.exists(hist_path):
        return jsonify({"error": "Not found"}), 404
    with open(hist_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    df = pd.DataFrame(data.get("results", []))
    csv_bytes = df.to_csv(index=False).encode("utf-8")
    return send_file(
        io.BytesIO(csv_bytes),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{history_id}.csv",  # Flask 2+ correct parameter
    )


@app.errorhandler(500)
def handle_500(e):
    return jsonify({"error": "Internal server error"}), 500


if __name__ == "__main__":
    # Set debug via environment if needed: FLASK_DEBUG=1
    app.run(debug=True)
