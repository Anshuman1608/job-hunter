"""Analytics on the job search, and a resume gap report.

    uv run python scripts/insights.py              # both
    uv run python scripts/insights.py funnel       # where applications get replies
    uv run python scripts/insights.py gaps         # skills that good-fit jobs ask for and the resume lacks

Prints JSON. Every rate comes with its sample size; with few applications the rates mean little.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys

import db
from matching import TitleFilter

CONFIG = db.ROOT / "config"
ROLE_KIND = {3: "AI-specific title", 2: "Platform / architect title", 1: "General engineering title", 0: "Other"}

# Skills and tools that job descriptions in this field name. Each entry: label, then alternative spellings.
VOCABULARY = [
    ("Python",), ("TypeScript",), ("JavaScript",), ("Java",), ("Golang",), ("Rust",), ("C++",), ("SQL",),
    ("React",), ("Next.js", "nextjs"), ("Node.js", "nodejs", "node js"), ("Electron",), ("FastAPI",), ("Django",),
    ("Flask",), ("GraphQL",), ("REST APIs", "rest api", "restful"), ("gRPC",), ("Microservices",),
    ("AWS",), ("Azure",), ("GCP", "google cloud"), ("Kubernetes", "k8s"), ("Docker",), ("Terraform",),
    ("CI/CD", "ci cd", "continuous integration"), ("Linux",), ("Kafka",), ("Redis",), ("Airflow",), ("Spark",),
    ("PostgreSQL", "postgres"), ("MongoDB",), ("Elasticsearch", "opensearch"), ("Snowflake",), ("Databricks",),
    ("LLMs", "llm", "large language model", "large language models"), ("Generative AI", "genai", "gen ai"),
    ("RAG", "retrieval-augmented", "retrieval augmented"), ("AI agents", "agentic", "agents", "multi-agent"),
    ("Orchestration",), ("LangChain",), ("LangGraph",), ("LlamaIndex",), ("MCP", "model context protocol"),
    ("Prompt engineering", "prompting", "prompt design"), ("Tool / function calling", "tool calling", "function calling"),
    ("Fine-tuning", "fine tuning", "finetuning", "lora"), ("Evaluation / evals", "evals", "llm evaluation", "evaluation frameworks"),
    ("Guardrails",), ("Vector databases", "vector database", "vector db", "pinecone", "weaviate", "qdrant", "pgvector", "milvus", "faiss"),
    ("Embeddings",), ("Semantic search",), ("Knowledge graphs", "knowledge graph"),
    ("OpenAI API", "openai"), ("Anthropic / Claude", "anthropic", "claude"), ("Gemini", "vertex ai"),
    ("AWS Bedrock", "bedrock"), ("Azure OpenAI",), ("Hugging Face", "huggingface", "transformers"),
    ("Open-source models", "open source models", "llama", "mistral", "self-hosted"), ("vLLM", "ollama", "tgi", "triton"),
    ("Model serving / inference", "model serving", "inference"), ("PyTorch",), ("TensorFlow",), ("scikit-learn", "sklearn"),
    ("MLOps",), ("LLMOps",), ("MLflow",), ("Machine learning", "ml models"), ("Deep learning",), ("NLP", "natural language processing"),
    ("Computer vision",), ("Speech / voice", "speech", "voice ai", "tts", "asr"), ("Recommendation systems", "recommender"),
    ("Data pipelines", "data pipeline", "etl"), ("Observability", "monitoring", "tracing", "opentelemetry"),
    ("Distributed systems",), ("System design",), ("Scalability", "scalable systems", "high-scale"),
    ("Security", "secure"), ("Data privacy", "pii", "redaction", "privacy"), ("Compliance", "soc 2", "gdpr", "iso 27001"),
    ("Authentication / SSO", "oauth", "sso", "saml"), ("Enterprise integrations", "connectors", "integrations"),
    ("Microsoft 365", "sharepoint", "office 365"), ("JIRA",), ("GitLab",), ("GitHub",), ("Salesforce",), ("Slack",),
    ("CLI tools", "cli", "command-line"), ("Desktop applications", "desktop application", "desktop app"),
    ("SDKs", "sdk"), ("Developer tools", "developer tooling", "devtools", "developer experience"),
    ("Plugins / extensions", "plugins", "plugin", "extensions"), ("Open source",),
    ("Customer-facing work", "customer-facing", "customer facing", "work with customers", "client-facing"),
    ("Stakeholder management", "stakeholders"), ("Mentoring", "mentor"), ("Technical leadership", "tech lead", "lead a team"),
    ("Architecture", "architect"), ("Product sense", "product thinking", "product mindset"),
    ("Testing", "unit tests", "test automation", "pytest"), ("Agile", "scrum"),
    ("Fintech / payments", "fintech", "payments", "banking"), ("Startups", "startup", "0 to 1", "zero to one"),
    ("Research papers", "publications", "research background"), ("A/B testing", "experimentation"),
    ("Streaming", "real-time systems", "websockets"), ("Cost optimisation", "cost optimization", "token cost"),
]


def pattern(terms: tuple) -> re.Pattern:
    body = "|".join(re.escape(t.lower()) for t in sorted(terms, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{body})(?![a-z0-9])")


def rate(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def funnel(con, prefs: dict) -> dict:
    titles = TitleFilter(prefs)
    tiers = {t["priority"]: t["label"] for t in prefs["locations"]["tiers"]}
    apps = db.applications(con, "a.status != 'apply_failed'")
    reached: dict[int, set] = {}
    first_reply: dict[int, str] = {}
    for r in con.execute("SELECT application_id, new_status, changed_at FROM status_history ORDER BY changed_at"):
        reached.setdefault(r["application_id"], set()).add(r["new_status"])
        if r["new_status"] in db.RESPONDED:
            first_reply.setdefault(r["application_id"], r["changed_at"])
    tier_of = {r["id"]: r["location_tier"] for r in con.execute("SELECT id, location_tier FROM jobs")}

    def group(key_fn) -> list[dict]:
        buckets: dict[str, dict] = {}
        for a in apps:
            b = buckets.setdefault(key_fn(a), {"applied": 0, "replied": 0, "interviews": 0, "rejected": 0, "waiting": 0})
            got = reached.get(a["app_id"], set())
            b["applied"] += 1
            b["replied"] += bool(got & set(db.RESPONDED))
            b["interviews"] += bool(got & set(db.REACHED_INTERVIEW))
            b["rejected"] += a["status"] == "rejected"
            b["waiting"] += a["status"] in db.WAITING
        rows = [{"group": k, **v, "reply_rate_pct": rate(v["replied"], v["applied"]),
                 "interview_rate_pct": rate(v["interviews"], v["applied"])} for k, v in buckets.items()]
        return sorted(rows, key=lambda r: -r["applied"])

    def score_band(a) -> str:
        s = a["match_score"]
        return "not scored" if s is None else "90+" if s >= 90 else "80-89" if s >= 80 else "70-79" if s >= 70 else "below 70"

    waits = [db.days_since(a["applied_at"]) - db.days_since(first_reply[a["app_id"]])
             for a in apps if a["app_id"] in first_reply]
    today = db.today()
    recent = lambda days: sum(1 for a in apps if db.days_since(a["applied_at"]) <= days)
    return {
        "note": "Rates are only meaningful with enough applications; treat any group under 10 as anecdotal.",
        "overall": db.compute_stats(con),
        "pace": {"last_7_days": recent(7), "last_30_days": recent(30), "as_of": today.isoformat()},
        "days_to_first_reply": {"median": statistics.median(waits) if waits else None, "replies_counted": len(waits)},
        "by_source": group(lambda a: a["source"] or "unknown"),
        "by_location": group(lambda a: tiers.get(tier_of.get(a["job_id"]), "not classified")),
        "by_role_kind": group(lambda a: ROLE_KIND[titles.level(a["title"])]),
        "by_match_score": group(score_band),
        "by_month": group(lambda a: a["applied_at"][:7]),
    }


def gaps(con, prefs: dict, profile: dict) -> dict:
    min_match = prefs.get("min_match_score", 70)
    scored = [dict(r) for r in con.execute(
        "SELECT title, description FROM jobs WHERE match_score >= ? AND description != ''", (min_match,))]
    basis = f"jobs Claude scored {min_match} or higher"
    if len(scored) < 20:  # not enough read-and-scored jobs yet: fall back to the rule-based score
        scored = [dict(r) for r in con.execute(
            "SELECT title, description FROM jobs WHERE COALESCE(match_score, pre_score) >= 70 AND description != ''")]
        basis = "jobs with a match or pre-score of 70 or higher (few jobs have been read and scored so far)"
    resume_path = db.DATA / "resume.txt"
    resume = resume_path.read_text(encoding="utf-8").lower() if resume_path.exists() else ""
    # "keywords" are search terms for pre-scoring, not claims about the user, so they are left out.
    claims = {k: v for k, v in profile.items() if not k.startswith(("keyword", "_", "target_roles"))}
    have = resume + "\n" + json.dumps(claims, ensure_ascii=False).lower()

    rows = []
    for terms in VOCABULARY:
        p = pattern(terms)
        n = sum(1 for j in scored if p.search(f"{j['title']}\n{j['description']}".lower()))
        if n:
            rows.append({"skill": terms[0], "jobs": n, "share_pct": rate(n, len(scored)), "on_resume": bool(p.search(have))})
    rows.sort(key=lambda r: -r["jobs"])
    return {
        "basis": basis,
        "jobs_analysed": len(scored),
        "note": "A skill is 'on_resume' if the word appears in the resume or profile. Missing does not mean the "
                "user lacks it: ask before suggesting it be added, and never add a skill they do not have.",
        "asked_for_but_not_on_resume": [r for r in rows if not r["on_resume"]][:25],
        "asked_for_and_on_resume": [r for r in rows if r["on_resume"]][:20],
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Job search analytics and resume gap report")
    ap.add_argument("report", nargs="?", default="all", choices=["all", "funnel", "gaps"])
    args = ap.parse_args()
    prefs = json.loads((CONFIG / "preferences.json").read_text(encoding="utf-8"))
    profile = json.loads((CONFIG / "profile.json").read_text(encoding="utf-8"))
    con = db.connect()
    try:
        out = {}
        if args.report in ("all", "funnel"):
            out["funnel"] = funnel(con, prefs)
        if args.report in ("all", "gaps"):
            out["gaps"] = gaps(con, prefs, profile)
    finally:
        con.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
