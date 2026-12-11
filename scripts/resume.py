"""Read the resume so Claude can build or refresh config/profile.json.

    uv run python scripts/resume.py --resume "C:\\path\\resume.pdf"    # PDF, DOCX, TXT or MD
    uv run python scripts/resume.py                 # read the same file again
    uv run python scripts/resume.py --status        # has the resume changed since setup?

Writes data/resume.txt, keeps a copy of the file in data/documents/ for uploads, and records
the file's hash in data/resume.json. Nothing here is ever committed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

import config
import db

FORMATS = {".pdf": "pdf", ".docx": "docx", ".txt": "text", ".md": "text", ".markdown": "text"}
MIN_CHARACTERS = 200          # less than this is not a readable resume
MIN_PER_PAGE = 80             # a PDF page with less text than this is probably a picture


class ResumeError(Exception):
    pass


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def meta_path() -> Path:
    return db.DATA / "resume.json"


def read_meta() -> dict:
    try:
        return json.loads(meta_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _pdf(path: Path) -> tuple[str, int]:
    from pypdf import PdfReader
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise ResumeError("This PDF is password protected. Save a copy without the password and try again.")
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except ResumeError:
        raise
    except Exception as e:
        raise ResumeError(f"Could not read this PDF ({type(e).__name__}). Try exporting it again, or use DOCX.") from None
    text = "\n\n".join(p for p in pages if p)
    if len(re.sub(r"\s", "", text)) < max(MIN_CHARACTERS, MIN_PER_PAGE * len(pages)):
        raise ResumeError(
            "This PDF has almost no text in it, so it is probably a scan or an image. "
            "Use the original document (DOCX, or a PDF exported from a word processor), or paste the "
            "resume into a .txt file.")
    return text, len(pages)


def _docx(path: Path) -> tuple[str, int]:
    import docx
    try:
        document = docx.Document(str(path))
    except Exception as e:
        raise ResumeError(f"Could not read this DOCX file ({type(e).__name__}).") from None
    parts: list[str] = []

    def table_text(table) -> None:
        for row in table.rows:
            seen, cells = set(), []
            for cell in row.cells:                 # merged cells repeat; keep each once
                if cell._tc not in seen:
                    seen.add(cell._tc)
                    if cell.text.strip():
                        cells.append(cell.text.strip())
            if cells:
                parts.append(" | ".join(cells))

    for section in document.sections:              # contact details often sit in the header
        for block in (section.header, section.footer):
            for p in block.paragraphs:
                if p.text.strip() and p.text.strip() not in parts:
                    parts.append(p.text.strip())
    for child in document.element.body.iterchildren():   # body order, tables in place
        if child.tag.endswith("}p"):
            text = "".join(t.text or "" for t in child.iter() if t.tag.endswith("}t")).strip()
            if text:
                parts.append(text)
        elif child.tag.endswith("}tbl"):
            table_text(next(t for t in document.tables if t._tbl is child))
    return "\n".join(parts), 1


def _text(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return data.decode(encoding), 1
        except UnicodeError:
            continue
    raise ResumeError("Could not read this text file; save it as UTF-8.")


def read_resume(path: Path) -> dict:
    """The resume's text. Raises ResumeError with a message the user can act on."""
    path = Path(path)
    if not path.is_file():
        raise ResumeError(f"Resume not found: {path}")
    kind = FORMATS.get(path.suffix.lower())
    if kind is None:
        hint = " Save it as DOCX or PDF first." if path.suffix.lower() in (".doc", ".rtf", ".odt", ".pages") else ""
        raise ResumeError(f"Unsupported resume format '{path.suffix}'. Use PDF, DOCX, TXT or MD.{hint}")
    text, pages = {"pdf": _pdf, "docx": _docx, "text": _text}[kind](path)
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n").replace("\x00", "")).strip()
    if len(text) < MIN_CHARACTERS:
        raise ResumeError(f"Only {len(text)} characters of text were found; that is too little for a resume.")
    return {"text": text, "pages": pages, "format": path.suffix.lower().lstrip(".")}


def extract(path: Path) -> dict:
    """Read the resume, write data/resume.txt, keep a copy for uploads, record the hash."""
    path = Path(path).expanduser().resolve()
    found = read_resume(path)
    db.DATA.mkdir(parents=True, exist_ok=True)
    target = db.DATA / "resume.txt"
    target.write_text(found["text"] + "\n", encoding="utf-8", newline="\n")
    documents = db.DATA / "documents"
    documents.mkdir(parents=True, exist_ok=True)
    copy = documents / path.name
    if copy.resolve() != path:
        shutil.copy2(path, copy)
    previous = read_meta()
    digest = sha256(path)
    meta = {"source": str(path), "copy": str(copy), "sha256": digest, "format": found["format"],
            "characters": len(found["text"]), "extracted_at": dt.datetime.now().isoformat(timespec="seconds")}
    meta_path().write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    words = len(found["text"].split())
    warnings = []
    if words < 100:
        warnings.append(f"Only {words} words were read. Check data/resume.txt against the resume before going on.")
    if found["format"] == "pdf" and words / max(1, found["pages"]) > 1400:
        warnings.append("Unusually dense text for a PDF; columns may have been read out of order.")
    return {"resume": str(path), "text_file": str(target), "upload_copy": str(copy), "format": found["format"],
            "pages": found["pages"], "characters": len(found["text"]), "words": words, "sha256": digest,
            "changed_since_last_read": bool(previous.get("sha256")) and previous["sha256"] != digest,
            "profile_exists": (config.config_dir() / "profile.json").exists(), "warnings": warnings}


def status(campaign: str = "default") -> dict:
    """Whether the resume file differs from the one the profile and search profile were built from."""
    cfg = config.load_optional(campaign)
    out = config.resume_state(cfg.prefs, cfg.search)
    if not read_meta():
        out["note"] = "The resume has not been read yet. Run resume.py --resume <path>."
    elif out["changed"]:
        out["note"] = "The resume has changed since setup. Run /job-hunt profile to refresh the profile and the search."
    return out


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Read the resume into data/resume.txt")
    ap.add_argument("--resume", help="path to the resume (PDF, DOCX, TXT or MD)")
    ap.add_argument("--status", action="store_true", help="report whether the resume changed since setup")
    ap.add_argument("--campaign", default="default")
    args = ap.parse_args()
    try:
        if args.status:
            out = status(args.campaign)
        else:
            source = read_meta().get("source")        # the user's own file, not the upload copy
            path = args.resume or (source if source and Path(source).is_file() else None) \
                or config.load_optional().prefs.get("resume_path")
            if not path:
                raise ResumeError("No resume given. Run: resume.py --resume <path to your resume>")
            out = extract(Path(path))
    except (ResumeError, config.ConfigError) as e:
        print(json.dumps({"error": str(e)}, indent=2, ensure_ascii=False))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
