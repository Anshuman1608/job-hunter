"""Build a resume variant for one job: the same facts, reordered. Never a new fact.

    uv run python scripts/tailor.py base                         # the profile as a plain resume
    uv run python scripts/tailor.py build --job-id 12 --spec data/documents/variants/12.json
    uv run python scripts/tailor.py list

A variant is described by a small JSON file that Claude writes:

    {
      "skills_first": ["Kafka", "Java"],                 # skills to lead with; the rest follow in their usual order
      "highlights": ["...", "..."],                      # which highlights to show, in this order
      "experience": {"Acme GmbH": ["point text", ...]}   # for a job, which of its points to show, in this order
    }

Everything named must already be in config/profile.json, word for word. `build` refuses
anything else. Every employer, title, date, degree and certification is always shown: a
variant chooses emphasis, it does not remove a qualification. The original resume file is
never changed. The variant (DOCX and text) and a diff against the base go to
data/documents/variants/ for the user to read before it is used.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

import config
import db


class TailorError(Exception):
    pass


def variants_dir() -> Path:
    return db.DATA / "documents" / "variants"


def _skills(profile: dict) -> list[str]:
    skills = profile.get("skills") or []
    if isinstance(skills, dict):
        skills = [s for items in skills.values() for s in (items if isinstance(items, list) else [items])]
    return [s for s in skills if isinstance(s, str) and s.strip()]


def _same(a: str, b: str) -> bool:
    squash = lambda s: re.sub(r"\s+", " ", str(s)).strip()
    return squash(a) == squash(b)


def _pick(wanted: list, allowed: list[str], what: str, problems: list[str]) -> list[str]:
    """The profile's own wording for each wanted item; anything not in the profile is a problem."""
    out = []
    for item in wanted:
        match = next((a for a in allowed if _same(a, item)), None)
        if match is None:
            problems.append(f'{what}: "{str(item)[:90]}" is not in the profile. A variant may only reorder and '
                            "select what the profile already says.")
        elif match not in out:
            out.append(match)
    return out


def apply_spec(profile: dict, spec: dict) -> dict:
    """The resume content for a variant. Raises TailorError listing everything the spec may not do."""
    problems: list[str] = []
    unknown = set(spec) - {"job_id", "skills_first", "highlights", "experience", "_note"}
    if unknown:
        problems.append(f"unknown keys: {', '.join(sorted(unknown))}. A variant has skills_first, highlights "
                        "and experience only; the summary, titles, dates, education and certifications are "
                        "always the profile's own.")
    skills = _skills(profile)
    lead = _pick(spec.get("skills_first") or [], skills, "skills_first", problems)
    highlights_all = [h for h in (profile.get("highlights") or []) if isinstance(h, str)]
    highlights = _pick(spec["highlights"], highlights_all, "highlights", problems) \
        if "highlights" in spec else highlights_all
    chosen = spec.get("experience") or {}
    if not isinstance(chosen, dict):
        problems.append("experience must map an employer's name to the points to show for it.")
        chosen = {}
    jobs = [j for j in (profile.get("experience") or []) if isinstance(j, dict)]
    names = [j.get("company") or "" for j in jobs]
    for name in chosen:
        if not any(_same(name, n) for n in names):
            problems.append(f'experience: "{name}" is not an employer in the profile.')
    experience = []
    for job in jobs:
        points_all = [p for p in (job.get("points") or []) if isinstance(p, str)]
        key = next((k for k in chosen if _same(k, job.get("company") or "")), None)
        points = _pick(chosen[key], points_all, f"experience[{job.get('company')}]", problems) \
            if key is not None else points_all
        if key is not None and points_all and not points:
            problems.append(f"experience[{job.get('company')}]: at least one point must stay; a job is never "
                            "left empty.")
        experience.append({**job, "points": points})
    if problems:
        raise TailorError("\n".join(problems))
    return {
        "name": profile.get("name") or "", "headline": profile.get("headline") or "",
        "contact": [x for x in (profile.get("email"), profile.get("phone"), profile.get("location"),
                                *((profile.get("links") or {}).values())) if x],
        "summary": profile.get("summary") or "",
        "skills": lead + [s for s in skills if s not in lead],
        "highlights": highlights, "experience": experience,
        "education": [e for e in (profile.get("education") or []) if isinstance(e, dict)],
        "certifications": [c if isinstance(c, str) else c.get("name", "") for c in (profile.get("certifications") or [])],
        "languages": [x for x in (profile.get("languages") or []) if isinstance(x, str)],
    }


def as_text(r: dict) -> str:
    lines = [r["name"], r["headline"], " | ".join(r["contact"]), ""]
    if r["summary"]:
        lines += ["SUMMARY", r["summary"], ""]
    if r["skills"]:
        lines += ["SKILLS", ", ".join(r["skills"]), ""]
    if r["highlights"]:
        lines += ["HIGHLIGHTS", *[f"- {h}" for h in r["highlights"]], ""]
    if r["experience"]:
        lines.append("EXPERIENCE")
        for j in r["experience"]:
            dates = " to ".join(x for x in (str(j.get("from") or ""), str(j.get("to") or "")) if x)
            lines.append(", ".join(x for x in (j.get("title"), j.get("company"), dates) if x))
            lines += [f"- {p}" for p in j["points"]]
            lines.append("")
    if r["education"]:
        lines += ["EDUCATION", *[", ".join(str(x) for x in (e.get("degree"), e.get("institution"), e.get("year")) if x)
                                 for e in r["education"]], ""]
    if r["certifications"]:
        lines += ["CERTIFICATIONS", *[f"- {c}" for c in r["certifications"] if c], ""]
    if r["languages"]:
        lines += ["LANGUAGES", ", ".join(r["languages"]), ""]
    return "\n".join(line for line in lines if line is not None).strip() + "\n"


def as_docx(r: dict, path: Path) -> None:
    import docx
    from docx.shared import Pt
    doc = docx.Document()
    doc.styles["Normal"].font.size = Pt(10.5)
    doc.add_heading(r["name"], level=0)
    if r["headline"]:
        doc.add_paragraph(r["headline"])
    if r["contact"]:
        doc.add_paragraph(" | ".join(r["contact"]))

    def section(title):
        doc.add_heading(title, level=1)

    if r["summary"]:
        section("Summary"); doc.add_paragraph(r["summary"])
    if r["skills"]:
        section("Skills"); doc.add_paragraph(", ".join(r["skills"]))
    if r["highlights"]:
        section("Highlights")
        for h in r["highlights"]:
            doc.add_paragraph(h, style="List Bullet")
    if r["experience"]:
        section("Experience")
        for j in r["experience"]:
            dates = " to ".join(x for x in (str(j.get("from") or ""), str(j.get("to") or "")) if x)
            line = doc.add_paragraph()
            line.add_run(", ".join(x for x in (j.get("title"), j.get("company")) if x)).bold = True
            if dates:
                line.add_run(f"   {dates}")
            for p in j["points"]:
                doc.add_paragraph(p, style="List Bullet")
    if r["education"]:
        section("Education")
        for e in r["education"]:
            doc.add_paragraph(", ".join(str(x) for x in (e.get("degree"), e.get("institution"), e.get("year")) if x))
    if r["certifications"]:
        section("Certifications")
        for c in r["certifications"]:
            if c:
                doc.add_paragraph(c, style="List Bullet")
    if r["languages"]:
        section("Languages"); doc.add_paragraph(", ".join(r["languages"]))
    doc.save(str(path))


def differences(base: dict, variant: dict) -> dict:
    """What the variant changed, in words the user can check."""
    left_out = []
    for b, v in zip(base["experience"], variant["experience"]):
        left_out += [{"employer": b.get("company"), "point": p} for p in b["points"] if p not in v["points"]]
    return {
        "skills_order": variant["skills"] if variant["skills"] != base["skills"] else "unchanged",
        "highlights_left_out": [h for h in base["highlights"] if h not in variant["highlights"]],
        "highlights_reordered": [h for h in variant["highlights"]] != [h for h in base["highlights"]
                                                                       if h in variant["highlights"]],
        "points_left_out": left_out,
        "points_reordered": any([p for p in v["points"]] != [p for p in b["points"] if p in v["points"]]
                                for b, v in zip(base["experience"], variant["experience"])),
        "added": [],                         # always empty: apply_spec refuses anything not in the profile
    }


def build(job_id: int, spec_path: Path) -> dict:
    cfg = config.load(need=("profile",))
    con = db.connect()
    try:
        job = con.execute("SELECT company, title FROM jobs WHERE id = ?", (job_id,)).fetchone()
    finally:
        con.close()
    if not job:
        raise TailorError(f"No job with id {job_id}.")
    try:
        spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise TailorError(f"Could not read the variant file: {e}") from None
    if not isinstance(spec, dict):
        raise TailorError("The variant file must hold a JSON object.")
    base = apply_spec(cfg.profile, {})
    variant = apply_spec(cfg.profile, spec)
    folder = variants_dir()
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", job["company"].lower()).strip("-")[:30]
    stem = folder / f"resume-{job_id}-{slug}"
    stem.with_suffix(".txt").write_text(as_text(variant), encoding="utf-8", newline="\n")
    as_docx(variant, stem.with_suffix(".docx"))
    diff = "\n".join(difflib.unified_diff(as_text(base).splitlines(), as_text(variant).splitlines(),
                                          "base resume", f"variant for {job['company']}", lineterm="", n=1))
    stem.with_suffix(".diff").write_text(diff + "\n", encoding="utf-8", newline="\n")
    return {"job_id": job_id, "company": job["company"], "title": job["title"],
            "variant": str(stem.with_suffix(".docx")), "text": str(stem.with_suffix(".txt")),
            "diff_file": str(stem.with_suffix(".diff")), "changes": differences(base, variant),
            "next": "Show the user the changes and the text. Use the variant only if they say yes: upload the "
                    f"DOCX and record it with tracker.py apply --resume \"{stem.with_suffix('.docx')}\". "
                    "Otherwise upload their own resume as usual."}


def write_base() -> dict:
    cfg = config.load(need=("profile",))
    base = apply_spec(cfg.profile, {})
    folder = variants_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "base.txt").write_text(as_text(base), encoding="utf-8", newline="\n")
    as_docx(base, folder / "base.docx")
    return {"text": str(folder / "base.txt"), "docx": str(folder / "base.docx"),
            "skills": len(base["skills"]), "highlights": len(base["highlights"]),
            "points": sum(len(j["points"]) for j in base["experience"]),
            "note": "This is the profile laid out as a resume: what every variant is built from. If it is thin, "
                    "add the resume's bullet points to experience[].points in the profile first."}


def listing() -> dict:
    folder = variants_dir()
    files = sorted(folder.glob("resume-*.docx")) if folder.exists() else []
    return {"variants": [{"file": str(f), "job_id": int(f.stem.split("-")[1])} for f in files]}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Resume variants that reorder the profile's facts for one job")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("base", help="write the profile as a plain resume")
    b = sub.add_parser("build", help="build a variant for a job from a variant file")
    b.add_argument("--job-id", type=int, required=True)
    b.add_argument("--spec", required=True, help="the variant JSON file")
    sub.add_parser("list", help="variants built so far")
    args = ap.parse_args()
    try:
        out = write_base() if args.command == "base" else listing() if args.command == "list" \
            else build(args.job_id, Path(args.spec))
    except (TailorError, config.ConfigError) as e:
        print(json.dumps({"error": str(e)}, indent=2, ensure_ascii=False))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
