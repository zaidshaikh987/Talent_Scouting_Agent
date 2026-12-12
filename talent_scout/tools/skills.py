"""Skills canonicalization, synonym merging, and single-count-per-posting extraction."""

from __future__ import annotations

import re
from collections import defaultdict

_SKILL_SYNONYMS: dict[str, str] = {
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "psql": "PostgreSQL",
    "pg": "PostgreSQL",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "ecmascript": "JavaScript",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "k8s": "Kubernetes",
    "kubernetes": "Kubernetes",
    "python": "Python",
    "python3": "Python",
    "py": "Python",
    "sql": "SQL",
    "t-sql": "SQL",
    "tsql": "SQL",
    "pl/sql": "SQL",
    "mysql": "MySQL",
    "sqlite": "SQLite",
    "mongodb": "MongoDB",
    "mongo": "MongoDB",
    "redis": "Redis",
    "aws": "AWS",
    "amazon web services": "AWS",
    "gcp": "GCP",
    "google cloud": "GCP",
    "google cloud platform": "GCP",
    "azure": "Azure",
    "microsoft azure": "Azure",
    "powerbi": "Power BI",
    "power bi": "Power BI",
    "tableau": "Tableau",
    "looker": "Looker",
    "metabase": "Metabase",
    "amplitude": "Amplitude",
    "dbt": "dbt",
    "airflow": "Airflow",
    "apache airflow": "Airflow",
    "spark": "Spark",
    "pyspark": "Spark",
    "apache spark": "Spark",
    "hadoop": "Hadoop",
    "kafka": "Kafka",
    "docker": "Docker",
    "terraform": "Terraform",
    "bigquery": "BigQuery",
    "snowflake": "Snowflake",
    "excel": "Excel",
    "ms excel": "Excel",
    "microsoft excel": "Excel",
    "react": "React",
    "reactjs": "React",
    "react.js": "React",
    "node": "Node.js",
    "nodejs": "Node.js",
    "node.js": "Node.js",
    "next.js": "Next.js",
    "nextjs": "Next.js",
    "fastapi": "FastAPI",
    "django": "Django",
    "flask": "Flask",
    "langgraph": "LangGraph",
    "langchain": "LangChain",
    "llm": "LLM",
    "llms": "LLM",
    "nlp": "NLP",
    "ai": "AI",
    "artificial intelligence": "AI",
    "genai": "GenAI",
    "generative ai": "GenAI",
    "rag": "RAG",
    "machine learning": "Machine Learning",
    "ml": "Machine Learning",
    "mlops": "MLOps",
    "scikit-learn": "Scikit-learn",
    "sklearn": "Scikit-learn",
    "pytorch": "PyTorch",
    "tensorflow": "TensorFlow",
    "pandas": "Pandas",
    "numpy": "NumPy",
    "polars": "Polars",
    "git": "Git",
    "ci/cd": "CI/CD",
    "cicd": "CI/CD",
    "devops": "DevOps",
    "full-stack": "Full-Stack",
    "fullstack": "Full-Stack",
    "full stack": "Full-Stack",
    "backend": "Backend",
    "back-end": "Backend",
    "back end": "Backend",
    "frontend": "Frontend",
    "front-end": "Frontend",
    "front end": "Frontend",
    "microservices": "Microservices",
    "distributed systems": "Distributed Systems",
    "system design": "System Design",
    "data engineering": "Data Engineering",
    "spring boot": "Spring Boot",
    "golang": "Go",
    "java": "Java",
    "scala": "Scala",
    "kotlin": "Kotlin",
    "ruby": "Ruby",
    "php": "PHP",
    "swift": "Swift",
    "html": "HTML",
    "css": "CSS",
    "etl": "ETL",
    "linux": "Linux",
    "agile": "Agile",
    "scrum": "Scrum",
    "saas": "SaaS",
    "cloud": "Cloud",
    "c/c++": "C/C++",
    "c++": "C++",
    "cpp": "C++",
    "c#": "C#",
    "csharp": "C#",
    "rust": "Rust",
    "graphql": "GraphQL",
    "rest api": "REST API",
    "restful": "REST API",
    "api": "API",
    "apis": "API",
    "google analytics": "Google Analytics",
    "rtos": "RTOS",
    "sap": "SAP",
    "erp": "ERP",
    "crm": "CRM",
    "salesforce": "Salesforce",
    "databricks": "Databricks",
    "ansible": "Ansible",
    "helm": "Helm",
    "prometheus": "Prometheus",
    "grafana": "Grafana",
    "jenkins": "Jenkins",
    "github actions": "GitHub Actions",
    "embedded": "Embedded Systems",
    "embedded software": "Embedded Systems",
    "embedded systems": "Embedded Systems",
    "firmware": "Firmware",
    "electronics": "Electronics",
    "virtualization": "Virtualization",
    "audio": "Audio Processing",
    "applied science": "Applied Science",
    "business consulting": "Business Consulting",
    "product management": "Product Management",
    "system administration": "System Administration",
}

# Build longest-first regex for known multi-char aliases; handle single-letter 'R' carefully.
_SORTED_ALIASES = sorted(_SKILL_SYNONYMS.keys(), key=len, reverse=True)
_ALIAS_PATTERN = re.compile(
    r"(?<![a-z0-9_+#.])("
    + "|".join(re.escape(alias) for alias in _SORTED_ALIASES)
    + r")(?![a-z0-9_+#]|\.[a-z0-9])",
    flags=re.IGNORECASE,
)
_R_LANG_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])R(?=\s*(?:,|/|&|\band\b|\bprogramming\b|\blanguage\b))"
)


def has_canonical_skill(raw: str) -> bool:
    """Return True if raw maps to a known canonical skill entry."""
    cleaned = raw.strip()
    if not cleaned:
        return False
    return cleaned == "R" or cleaned.lower() in _SKILL_SYNONYMS


def canonicalize(raw: str) -> str:
    """Map a raw skill string to its canonical form, or trimmed lowercase if unknown."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if cleaned == "R":
        return "R"
    return _SKILL_SYNONYMS.get(cleaned.lower(), cleaned.lower())


_ROLE_SUFFIX_RE = re.compile(
    r"\b(?:engineer|developer|analyst|consultant|architect|manager|director|specialist|"
    r"scientist|lead|coordinator|intern|administrator)s?$",
    flags=re.IGNORECASE,
)


def is_role_title_skill(raw: str, target_role: str = "") -> bool:
    """Return True if a candidate token is a job title rather than a technical/domain skill."""
    cleaned = " ".join(raw.strip().lower().split())
    if not cleaned or has_canonical_skill(cleaned):
        return False
    role_norm = " ".join(target_role.strip().lower().split())
    if role_norm and cleaned == role_norm:
        return True
    return bool(_ROLE_SUFFIX_RE.search(cleaned))


def format_skill_display(raw: str) -> str:
    """Format a skill for client-ready brief output using canonical or clean Title Case."""
    canon = canonicalize(raw)
    if not canon:
        return ""
    if has_canonical_skill(canon):
        return canon
    words = canon.split()
    return " ".join(w.upper() if len(w) <= 3 and w.isalpha() else w.capitalize() for w in words)


def extract_skills(text: str) -> tuple[list[str], dict[str, list[str]]]:
    """Extract unique canonical skills (counted once per posting) and matched surface variants."""
    if not text.strip():
        return [], {}

    variants_by_canon: dict[str, set[str]] = defaultdict(set)
    for match in _ALIAS_PATTERN.finditer(text):
        surface = match.group(1).strip()
        canon = canonicalize(surface)
        if canon:
            variants_by_canon[canon].add(surface)

    for match in _R_LANG_PATTERN.finditer(text):
        variants_by_canon["R"].add(match.group(0).strip())

    canonical_list = sorted(variants_by_canon.keys())
    variants_dict = {canon: sorted(variants_by_canon[canon]) for canon in canonical_list}
    return canonical_list, variants_dict
