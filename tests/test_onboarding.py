"""Resume onboarding: reading the resume, the evidence check, the generated config, the preview.

The one step code cannot do is write profile.json from the resume text; that is Claude's job
in a real setup. Here a hand-written profile beside each sample resume stands in for it.
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
from pathlib import Path

import pytest

import helpers
from helpers import run_cli

RESUMES = helpers.FIXTURES / "resumes"
REPO_CONFIG = helpers.FIXTURES.parent.parent / "config"
PRESETS = helpers.FIXTURES.parent.parent / "presets"


@pytest.fixture
def folder(data_dir, tmp_path) -> Path:
    """An empty config folder, as a new user has, with only the shipped company list."""
    target = tmp_path / "config"
    target.mkdir()
    shutil.copy(REPO_CONFIG / "companies.json", target / "companies.json")
    return target


def make_pdf(path: Path, lines: list[str]) -> None:
    """A small real PDF with one page of text."""
    text = "BT /F1 11 Tf 50 780 Td 14 TL " + " ".join(
        "(" + line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)") + ") Tj T*" for line in lines) + " ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text.encode("latin-1")), text.encode("latin-1")),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    path.write_bytes(bytes(out))


RESUME_LINES = (RESUMES / "marketing_us.txt").read_text(encoding="utf-8").splitlines()


# ---------------------------------------------------------------- reading the resume

@pytest.mark.parametrize("name", ["backend_germany.md", "marketing_us.txt", "nurse_canada.txt"])
def test_text_resumes_are_read(folder, data_dir, name):
    code, out = run_cli("resume", "--resume", RESUMES / name)
    assert code == 0, out
    text = (data_dir / "resume.txt").read_text(encoding="utf-8")
    assert out["characters"] == len(text.strip()) and out["words"] > 100 and out["warnings"] == []
    assert (data_dir / "documents" / name).exists()
    meta = json.loads((data_dir / "resume.json").read_text(encoding="utf-8"))
    assert meta["sha256"] == out["sha256"] and len(out["sha256"]) == 64
    assert out["profile_exists"] is False and out["changed_since_last_read"] is False


def test_docx_resume_keeps_tables_and_headers(folder, data_dir, tmp_path):
    import docx
    doc = docx.Document()
    doc.sections[0].header.paragraphs[0].text = "Marcus Odell | marcus.odell@example.com"
    for line in RESUME_LINES[2:14]:
        doc.add_paragraph(line)
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "SEO", "Google Ads"
    table.cell(1, 0).text, table.cell(1, 1).text = "HubSpot", "Salesforce"
    doc.add_paragraph("B.A. Communications, University of Texas at Austin, 2019")
    path = tmp_path / "resume.docx"
    doc.save(str(path))

    code, out = run_cli("resume", "--resume", path)
    assert code == 0 and out["format"] == "docx", out
    text = (data_dir / "resume.txt").read_text(encoding="utf-8")
    assert "marcus.odell@example.com" in text and "SEO | Google Ads" in text and "HubSpot | Salesforce" in text
    assert text.index("Brightloom") < text.index("SEO | Google Ads") < text.index("B.A. Communications")


def test_pdf_resume_is_read(folder, data_dir, tmp_path):
    path = tmp_path / "resume.pdf"
    make_pdf(path, [line for line in RESUME_LINES if line.strip()])
    code, out = run_cli("resume", "--resume", path)
    assert code == 0 and out["format"] == "pdf" and out["pages"] == 1, out
    text = (data_dir / "resume.txt").read_text(encoding="utf-8")
    assert "Brightloom Software" in text and "HubSpot Inbound Marketing" in text


def test_a_scanned_pdf_is_refused_with_advice(folder, data_dir, tmp_path):
    from pypdf import PdfWriter
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=842)
    path = tmp_path / "scan.pdf"
    with open(path, "wb") as f:
        writer.write(f)
    code, out = run_cli("resume", "--resume", path)
    assert code == 1 and "scan" in out["error"] and "DOCX" in out["error"]
    assert not (data_dir / "resume.txt").exists()


def test_unreadable_inputs_get_a_plain_message(folder, tmp_path):
    old = tmp_path / "resume.doc"
    old.write_bytes(b"\xd0\xcf\x11\xe0")
    short = tmp_path / "short.txt"
    short.write_text("Jo Bloggs, engineer", encoding="utf-8")
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf at all")
    for path, words in ((old, "Save it as DOCX or PDF"), (short, "too little"), (broken, "Could not read this PDF"),
                        (tmp_path / "missing.pdf", "not found")):
        code, out = run_cli("resume", "--resume", path)
        assert code == 1 and words in out["error"], out
    code, out = run_cli("resume")
    assert code == 1 and "No resume given" in out["error"]


# ---------------------------------------------------------------- the evidence check

def set_up_profile(folder: Path, name: str, **changes) -> dict:
    stem = name.rsplit(".", 1)[0]
    code, out = run_cli("resume", "--resume", RESUMES / name)
    assert code == 0, out
    profile = json.loads((RESUMES / f"{stem}.profile.json").read_text(encoding="utf-8"))
    profile.update(changes)
    (folder / "profile.json").write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
    return profile


def evidence_errors(profile: dict) -> dict[str, str]:
    config = importlib.import_module("config")
    checker = config._Checker()
    assert config.check_evidence(profile, checker) == "checked"
    return {e["key"]: e["problem"] for e in checker.errors}


@pytest.mark.parametrize("name", ["backend_germany.md", "marketing_us.txt", "nurse_canada.txt"])
def test_a_profile_that_follows_the_resume_passes(folder, name):
    assert evidence_errors(set_up_profile(folder, name)) == {}


def test_invented_facts_are_named(folder):
    profile = set_up_profile(folder, "backend_germany.md")
    profile["skills"] += ["Rust", "Go"]                                 # "Go" must not match "Logistik"
    profile["experience"][1]["title"] = "Staff Engineer"
    profile["education"][0]["degree"] = "M.Sc. Computer Science"
    profile["certifications"].append("Certified Kubernetes Administrator")
    profile["current_company"] = "Nordlicht"                            # a shorter form of the real name is fine
    profile["highlights"].append("Cut cloud spend by 35% across 12 services")
    profile["experience"][0]["points"].append("Led a team of 9 engineers")
    errors = evidence_errors(profile)
    assert set(errors) == {"skills[12]", "skills[13]", "experience[1].title", "education[0].degree",
                           "certifications[1]", "highlights[2]", "experience[0].points[1]"}
    assert '"Rust" is not in the resume' in errors["skills[12]"]
    assert "the number 35 is not in the resume" in errors["highlights[2]"]
    assert "the number 9 is not in the resume" in errors["experience[0].points[1]"]


def test_spelling_differences_are_not_inventions(folder):
    profile = set_up_profile(folder, "backend_germany.md")
    profile["skills"] += ["SpringBoot", "micro-services", "REST"]
    profile["education"][0]["degree"] = "BSc Computer Science"
    profile["highlights"] = ["Processes 4 million transactions a day; deployment went from 45 minutes to 6."]
    assert evidence_errors(profile) == {}


def test_what_the_user_confirmed_is_accepted(folder):
    profile = set_up_profile(folder, "nurse_canada.txt")
    profile["skills"].append("Phlebotomy")
    profile["highlights"].append("Trained 14 new graduate nurses")
    assert set(evidence_errors(profile)) == {"skills[8]", "highlights[1]"}
    profile["confirmed_by_user"] = [{"item": "Phlebotomy", "date": "2026-12-11"},
                                    {"item": "Trained 14 new graduate nurses", "date": "2026-12-11"}]
    assert evidence_errors(profile) == {}
    profile["confirmed_by_user"] = ["Phlebotomy"]                       # no date: not a confirmation
    errors = evidence_errors(profile)
    assert "confirmed_by_user" in errors and "skills[8]" in errors


def test_validate_reports_the_evidence_check(folder):
    set_up_profile(folder, "marketing_us.txt", skills=["SEO", "Kubernetes"])
    run_cli("onboard", "preferences", "--country", "United States", "--city", "Austin")
    run_cli("onboard", "search", "--preset", "marketing")
    code, out = run_cli("config", "validate")
    assert code == 1 and out["evidence"] == "checked"
    assert [(e["file"], e["key"]) for e in out["errors"]] == [("profile.json", "skills[1]")]


# ---------------------------------------------------------------- presets

def test_every_preset_is_a_valid_search_profile():
    config = importlib.import_module("config")
    names = sorted(f.stem for f in PRESETS.glob("*.json") if f.stem != "legacy-v1")
    assert len(names) >= 10
    for name in names:
        preset = json.loads((PRESETS / f"{name}.json").read_text(encoding="utf-8"))
        checker = config._Checker()
        config.check_search(config._with_defaults(preset, config.SEARCH_DEFAULTS), checker, name)
        assert checker.errors == [] and checker.warnings == [], name
        assert preset["_about"] and preset["titles"]["strong"] and preset["titles"]["exclude"], name
        assert {g[0].lower() for g in preset["vocabulary"]} == set(preset["keywords"]), name


@pytest.mark.parametrize("name, expected", [("backend_germany.md", "software-backend"),
                                            ("marketing_us.txt", "marketing")])
def test_the_closest_preset_is_listed_first(folder, name, expected):
    set_up_profile(folder, name)
    code, out = run_cli("onboard", "presets")
    assert code == 0 and out["presets"][0]["preset"] == expected, out["presets"][:3]
    assert out["presets"][0]["titles_matched"]


def test_no_preset_fits_a_field_that_is_not_shipped(folder):
    set_up_profile(folder, "nurse_canada.txt")
    _, out = run_cli("onboard", "presets")
    assert all(not p["titles_matched"] and p["skills_found"] <= 2 for p in out["presets"])


# ---------------------------------------------------------------- generated config

def test_preferences_from_answers(folder):
    code, out = run_cli("resume", "--resume", RESUMES / "backend_germany.md")
    code, out = run_cli("onboard", "preferences", "--country", "germany", "--city", "Berlin",
                        "--city", "Munich=munich,münchen", "--remote", "last", "--currency", "eur",
                        "--expected-salary", "95000", "--notice-days", "90", "--mail", "lena@gmail.com",
                        "--block", "Nordlicht Payments", "--wish", "Zalando")
    assert code == 0 and out["written"] == ["preferences.json", "answers.json"], out
    prefs = json.loads((folder / "preferences.json").read_text(encoding="utf-8"))
    assert [(t["priority"], t["label"], t["location_score"]) for t in prefs["locations"]["tiers"]] == \
        [(1, "Berlin", 15), (2, "Munich", 12), (3, "Remote", 10)]
    assert prefs["locations"]["tiers"][1]["match"] == ["munich", "münchen"]
    assert prefs["home"]["country"] == "Germany" and "emea" in prefs["home"]["work_regions"]
    assert prefs["salary"] == {"currency": "EUR", "period": "year", "current": None, "expected": 95000.0}
    assert prefs["mail"] == {"provider": "gmail", "host": "imap.gmail.com", "address": "lena@gmail.com"}
    assert prefs["resume_path"].endswith("backend_germany.md") and prefs["discreet"] is True
    assert json.loads((folder / "answers.json").read_text(encoding="utf-8"))["answers"] == []

    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin")
    assert code == 1 and "--force" in out["error"]
    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--city", "Hamburg", "--force")
    assert code == 0 and Path(out["replaced_copy"]).exists()


def test_preferences_refuses_answers_that_cannot_work(folder):
    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--remote", "no")
    assert code == 1 and "Nothing to search" in out["error"]
    code, out = run_cli("onboard", "preferences", "--country", "Germany", "--mail", "lena@posteo.de")
    assert code == 1 and "--mail-host" in out["error"]
    assert not (folder / "preferences.json").exists()
    code, out = run_cli("onboard", "preferences", "--country", "Wakanda", "--currency", "usd")
    assert code == 0 and "no built-in region list" in out["notes"][0]


def test_search_profile_from_a_preset_is_narrowed_to_the_resume(folder):
    set_up_profile(folder, "backend_germany.md")
    code, out = run_cli("onboard", "search", "--preset", "software-backend", "--want", "Platform Engineer")
    assert code == 0 and out["seniority_band"] == "senior", out
    search = json.loads((folder / "searches" / "default.json").read_text(encoding="utf-8"))
    assert {"java", "kotlin", "kafka", "postgresql", "spring boot"} <= set(search["keywords"])
    assert not {"python", "ruby", "php", "mongodb"} & set(search["keywords"])       # in the preset, not the resume
    assert "Python" in out["preset_skills_not_in_resume"]
    assert search["seniority"]["target"] == ["senior", "sr", "iii"] and "intern" in search["titles"]["exclude"]
    assert search["generated_from"]["confirmed"] is False and len(search["generated_from"]["resume_sha256"]) == 64
    assert out["target_titles_added"] == [] and out["adjacent_titles_added"] == []    # the preset has them

    matching = importlib.import_module("matching")
    titles = matching.TitleFilter(search)
    assert titles.level("Senior Backend Engineer") == 3 and titles.level("Software Engineer II") == 2
    assert titles.level("Frontend Engineer") == 0 and titles.level("Engineering Manager") == 0


def test_an_exclude_term_never_hides_the_users_own_title(folder):
    set_up_profile(folder, "marketing_us.txt")
    code, out = run_cli("onboard", "search", "--preset", "software-backend", "--want", "Head of Growth")
    assert code == 0
    assert {"marketing", "manager", "head", "head of"} <= set(out["exclude_terms_removed"])
    search = json.loads((folder / "searches" / "default.json").read_text(encoding="utf-8"))
    titles = importlib.import_module("matching").TitleFilter(search)
    assert titles.level("Marketing Manager") == 3 and titles.level("Head of Growth") == 3
    assert titles.level("Content Marketing Specialist") == 2          # a role held before: adjacent
    assert out["adjacent_titles_added"] == ["content marketing specialist"]


def test_search_profile_without_a_preset(folder):
    set_up_profile(folder, "nurse_canada.txt")
    code, out = run_cli("onboard", "search", "--preset", "none", "--want", "Clinical Nurse Educator")
    assert code == 0 and out["seniority_band"] == "mid" and out["keywords"] == 8, out
    search = json.loads((folder / "searches" / "default.json").read_text(encoding="utf-8"))
    assert search["titles"]["strong"] == ["clinical nurse educator", "registered nurse"]
    assert search["titles"]["base"] == ["educator", "nurse"]
    assert search["keywords"]["triage"] == 3 and 6 <= search["keyword_full_marks"] <= 30

    code, out = run_cli("onboard", "search", "--preset", "none")
    assert code == 1 and "--force" in out["error"]
    code, out = run_cli("onboard", "search", "--preset", "nursing", "--force")
    assert code == 1 and "No preset named" in out["error"]


# ---------------------------------------------------------------- preview

def use_recorded_postings():
    """Make search.fetch serve the recorded postings, as helpers.run_search does."""
    search = importlib.import_module("search")
    today, postings = helpers.load_postings()
    search.BOARDS, search.ATS = helpers.fake_sources(postings)
    search.ThreadPoolExecutor = helpers._SyncPool
    search.as_completed = lambda tasks: list(tasks)
    return today, postings


def backend_setup(folder):
    set_up_profile(folder, "backend_germany.md")
    run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin", "--city", "Munich")
    code, out = run_cli("onboard", "search", "--preset", "software-backend")
    assert code == 0, out


def test_preview_shows_what_is_kept_and_what_the_title_filter_dropped(folder, data_dir):
    backend_setup(folder)
    use_recorded_postings()
    code, out = run_cli("preview")
    assert code == 0 and out["fresh_fetch"] is True and out["confirmed"] is False, out
    assert out["kept"] > 0 and len(out["best"]) == min(15, out["kept"])
    assert out["best"] == sorted(out["best"], key=lambda r: -r["pre_score"])
    assert len(out["dropped_by_title"]) == 15 and out["dropped"]["title"] >= 15
    weights = [r["keyword_weight"] for r in out["dropped_by_title"]]
    assert weights == sorted(weights, reverse=True) and weights[0] > 0
    assert all(r["why"] in ("excluded by the term", "matched no title list") for r in out["dropped_by_title"])
    assert out["exclude_terms"] and all(t["dropped"] >= 1 and t["examples"] for t in out["exclude_terms"])
    assert not (data_dir / "tracker.db").exists() or \
        importlib.import_module("db").connect().execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_preview_reuses_the_fetch_and_reflects_an_edit(folder, data_dir):
    backend_setup(folder)
    use_recorded_postings()
    _, first = run_cli("preview")
    search_mod = importlib.import_module("search")
    search_mod.BOARDS = {name: (lambda **k: (_ for _ in ()).throw(AssertionError("fetched again")))
                         for name in search_mod.BOARDS}
    code, again = run_cli("preview")
    assert code == 0 and again["fresh_fetch"] is False and again["kept"] == first["kept"]

    # the user says: "I do want frontend roles"; the same cached fetch now keeps them
    path = folder / "searches" / "default.json"
    search = json.loads(path.read_text(encoding="utf-8"))
    removed = [t for t in search["titles"]["exclude"] if t.startswith("front")]
    search["titles"]["exclude"] = [t for t in search["titles"]["exclude"] if t not in removed]
    search["titles"]["related"].append("frontend")
    path.write_text(json.dumps(search), encoding="utf-8")
    code, edited = run_cli("preview")
    assert code == 0 and edited["fresh_fetch"] is False
    assert edited["dropped"]["title"] < first["dropped"]["title"]
    assert "frontend" not in {t["term"] for t in edited["exclude_terms"]}

    # changing where the user can work makes the cached fetch stale
    run_cli("onboard", "preferences", "--country", "Germany", "--city", "Hamburg", "--force")
    code, out = run_cli("preview")
    assert code == 1 or out.get("fresh_fetch") is True       # the stubbed boards refuse, or it refetched


def test_preview_refuses_a_broken_profile(folder):
    backend_setup(folder)
    path = folder / "searches" / "default.json"
    search = json.loads(path.read_text(encoding="utf-8"))
    search["keywords"]["java"] = "five"
    path.write_text(json.dumps(search), encoding="utf-8")
    code, out = run_cli("preview")
    assert code == 1 and out["errors"][0]["key"] == "keywords.java"
    use_recorded_postings()
    code, text = run_cli("search", "--dry-run")
    assert code != 0


def test_confirm_needs_a_preview_first(folder):
    backend_setup(folder)
    code, out = run_cli("preview", "--confirm")
    assert code == 1 and "preview" in out["error"]


# ---------------------------------------------------------------- resume changes

def test_a_changed_resume_is_noticed(folder, data_dir, tmp_path):
    resume = tmp_path / "resume.md"
    shutil.copy(RESUMES / "backend_germany.md", resume)
    run_cli("resume", "--resume", resume)
    profile = json.loads((RESUMES / "backend_germany.profile.json").read_text(encoding="utf-8"))
    (folder / "profile.json").write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
    run_cli("onboard", "preferences", "--country", "Germany", "--city", "Berlin")
    run_cli("onboard", "search", "--preset", "software-backend")
    use_recorded_postings()
    run_cli("preview")
    assert run_cli("preview", "--confirm")[0] == 0
    config = importlib.import_module("config")
    assert config.load().warnings == []
    code, out = run_cli("resume", "--status")
    assert code == 0 and out["changed"] is False

    resume.write_text(resume.read_text(encoding="utf-8") + "\n- Added Go to the stack in 2026.\n", encoding="utf-8")
    code, out = run_cli("resume", "--status")
    assert out["changed"] is True and "/job-hunt profile" in out["note"]
    assert any("/job-hunt profile" in w for w in config.load().warnings)

    # reading it again and confirming the refreshed search clears the notice
    code, out = run_cli("resume")
    assert code == 0 and out["changed_since_last_read"] is True
    assert any("/job-hunt profile" in w for w in config.load().warnings)       # search profile is still the old one
    assert run_cli("preview", "--confirm")[0] == 0
    assert config.load().warnings == [] and run_cli("resume", "--status")[1]["changed"] is False


# ---------------------------------------------------------------- the whole path

SETUPS = {
    "backend_germany.md": (["--country", "Germany", "--city", "Berlin", "--currency", "EUR"], "software-backend", []),
    "marketing_us.txt": (["--country", "United States", "--city", "Austin", "--city", "New York=new york,nyc",
                          "--currency", "USD", "--block", "Brightloom Software"], "marketing", []),
    "nurse_canada.txt": (["--country", "Canada", "--city", "Toronto", "--remote", "last"], "none",
                         ["--want", "Clinical Nurse Educator"]),
}


@pytest.mark.parametrize("name", list(SETUPS))
def test_from_an_empty_config_to_a_confirmed_search(folder, data_dir, name):
    """Phase 2's goal: a resume in, a confirmed search out, and no file edited by hand."""
    answers, preset, wants = SETUPS[name]
    code, out = run_cli("onboard", "status")
    assert out["ready"] is False and out["next"].startswith("resume read")

    assert run_cli("resume", "--resume", RESUMES / name)[0] == 0
    assert run_cli("onboard", "status")[1]["next"].startswith("profile written")
    shutil.copy(RESUMES / f"{name.rsplit('.', 1)[0]}.profile.json", folder / "profile.json")    # Claude's step

    assert run_cli("onboard", "preferences", *answers)[0] == 0
    if preset != "none":
        assert run_cli("onboard", "presets")[1]["presets"][0]["preset"] == preset
    code, out = run_cli("onboard", "search", "--preset", preset, *wants)
    assert code == 0, out

    code, out = run_cli("config", "validate")
    assert code == 0 and out["errors"] == [] and out["evidence"] == "checked", out
    assert [w["problem"] for w in out["warnings"]] == [importlib.import_module("config").load().warnings[0]]
    assert run_cli("onboard", "status")[1]["next"].startswith("search confirmed")

    today, postings = use_recorded_postings()
    code, out = run_cli("preview")
    assert code == 0 and out["errors"] == [] and out["postings_in_your_locations"] > 0, out
    if preset != "none":
        assert out["kept"] > 0 and out["best"]
    code, out = run_cli("preview", "--confirm")
    assert code == 0, out

    code, out = run_cli("onboard", "status")
    assert out["ready"] is True and out["next"] == "Setup is complete." and out["errors"] == []
    assert run_cli("config", "validate")[1] == {"ok": True, "version": 2, "evidence": "checked",
                                                "errors": [], "warnings": []}

    os.environ["JOB_HUNTER_CONFIG"] = str(folder)
    code, summary, added = helpers.run_search(postings, today, "--dry-run", config=folder)
    assert code == 0 and summary["config_warnings"] == [] and summary["errors"] == []
