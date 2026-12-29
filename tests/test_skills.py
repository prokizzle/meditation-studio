"""The skills and plugin files stay valid. Runs scripts/check-skills.py on the repo and on broken copies."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_skills", ROOT / "scripts" / "check-skills.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load_checker()

GOOD = "---\nname: demo\ndescription: Use when demoing.\n---\n\nCall the `job_status` tool.\n"


def _tree(tmp_path, skill_md, name="demo", extra=None):
    (tmp_path / "skills" / name).mkdir(parents=True)
    (tmp_path / "skills" / name / "SKILL.md").write_text(skill_md, encoding="utf-8")
    for rel, text in (extra or {}).items():
        (tmp_path / "skills" / name / rel).write_text(text, encoding="utf-8")
    return tmp_path


def _problems(tmp_path):
    return checker.check_skills(tmp_path, tool_names={"job_status", "build_course"})


def test_repo_skills_pass():
    assert checker.check_skills(ROOT) == []


def test_good_skill_passes(tmp_path):
    assert _problems(_tree(tmp_path, GOOD)) == []


def test_missing_frontmatter_fails(tmp_path):
    problems = _problems(_tree(tmp_path, "no frontmatter here\n"))
    assert any("frontmatter" in p for p in problems)


@pytest.mark.parametrize("field", ["name", "description"])
def test_missing_field_fails(tmp_path, field):
    text = "\n".join(l for l in GOOD.splitlines() if not l.startswith(field + ":")) + "\n"
    assert any(field in p for p in _problems(_tree(tmp_path, text)))


def test_name_must_match_folder(tmp_path):
    problems = _problems(_tree(tmp_path, GOOD, name="other"))
    assert any("does not match folder" in p for p in problems)


# Stand-in names: the real list lives outside the repo (see scripts/check-skills.py).
SAMPLE_FORBIDDEN = ("zorblax", r"\bquimby\b")


def _forbidden_problems(tmp_path):
    return checker.check_skills(tmp_path, tool_names={"job_status"}, forbidden_names=SAMPLE_FORBIDDEN)


@pytest.mark.parametrize("word", ["Zorblax", "zorblax-app", "QUIMBY"])
def test_forbidden_names_fail(tmp_path, word):
    problems = _forbidden_problems(_tree(tmp_path, GOOD + f"Written for {word}.\n"))
    assert any("forbidden name" in p for p in problems)


def test_forbidden_pattern_respects_word_boundaries(tmp_path):
    assert _forbidden_problems(_tree(tmp_path, GOOD + "Written for quimbys.\n")) == []


def test_forbidden_name_in_any_file_fails(tmp_path):
    problems = _forbidden_problems(_tree(tmp_path, GOOD, extra={"notes.md": "by zorblax"}))
    assert any("notes.md" in p and "forbidden name" in p for p in problems)


def test_no_forbidden_names_skips_the_check(tmp_path):
    tree = _tree(tmp_path, GOOD + "Written for zorblax.\n")
    assert checker.check_skills(tree, tool_names={"job_status"}, forbidden_names=()) == []


def test_parse_forbidden_names_splits_commas_and_lines():
    text = "# comment\nzorblax, quimby\n\n  ,frob  \n"
    assert checker.parse_forbidden_names(text) == ("zorblax", "quimby", "frob")


def test_forbidden_names_come_from_env_first(tmp_path):
    (tmp_path / checker.FORBIDDEN_FILE).write_text("fromfile\n", encoding="utf-8")
    env = {checker.FORBIDDEN_ENV: "fromenv,other"}
    assert checker.load_forbidden_names(tmp_path, environ=env) == ("fromenv", "other")


def test_forbidden_names_fall_back_to_file(tmp_path):
    (tmp_path / checker.FORBIDDEN_FILE).write_text("fromfile\n", encoding="utf-8")
    assert checker.load_forbidden_names(tmp_path, environ={checker.FORBIDDEN_ENV: " "}) == ("fromfile",)


def test_forbidden_names_default_to_none(tmp_path):
    assert checker.load_forbidden_names(tmp_path, environ={}) == ()
    assert checker.forbidden_regex(()) is None


def test_invalid_forbidden_pattern_raises():
    with pytest.raises(ValueError, match="invalid forbidden-name pattern"):
        checker.forbidden_regex(("(unclosed",))


def test_forbidden_names_file_is_git_ignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert checker.FORBIDDEN_FILE in ignored


def test_main_reports_skipped_check_without_names(monkeypatch, capsys):
    monkeypatch.setattr(checker, "load_forbidden_names", lambda root: ())
    assert checker.main() == 0
    assert "forbidden-name check skipped" in capsys.readouterr().err


def test_main_fails_on_invalid_pattern(monkeypatch, capsys):
    monkeypatch.setattr(checker, "load_forbidden_names", lambda root: ("(unclosed",))
    assert checker.main() == 1
    assert "invalid forbidden-name pattern" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["mem0", "auggie", "knowledge-graph"])
def test_third_party_server_names_fail(tmp_path, name):
    problems = _problems(_tree(tmp_path, GOOD + f"Use {name} for memory.\n"))
    assert any("third-party MCP server" in p for p in problems)


def test_unknown_tool_fails(tmp_path):
    problems = _problems(_tree(tmp_path, GOOD + "Then call the `make_tea` tool.\n"))
    assert any("make_tea" in p for p in problems)


def test_tool_before_noun_form_checked(tmp_path):
    problems = _problems(_tree(tmp_path, GOOD + "Run tool `make_tea` next.\n"))
    assert any("make_tea" in p for p in problems)


def test_server_tools_come_from_server_source():
    names = checker.server_tool_names(ROOT)
    assert names == {"process_recording", "voice_script", "edit_audio", "build_course", "job_status"}


def test_every_server_tool_is_used_by_a_skill():
    text = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "skills").glob("*/SKILL.md"))
    for name in checker.server_tool_names(ROOT):
        assert f"`{name}`" in text, name


def test_journey_has_eight_phases_and_credit():
    text = (ROOT / "skills" / "meditation-journey" / "SKILL.md").read_text(encoding="utf-8")
    for n in range(1, 9):
        assert f"Phase {n}" in text
    assert "Inspired by the guided journeys in wondelai/skills" in text
    assert "https://github.com/wondelai/skills" in text
    assert "docs/MEDITATION-JOURNEY-PLAN.md" in text
    assert "skipped: reason" in text


def test_plugin_json():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "meditation-studio"
    assert plugin["version"] == "0.1.0"
    assert plugin["license"] == "AGPL-3.0-only"
    assert plugin["mcpServers"]["meditation-studio"] == {
        "command": "uv",
        "args": ["run", "--project", "${CLAUDE_PLUGIN_ROOT}", "meditation-studio-mcp"],
    }


def test_marketplace_json():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert market["name"] == "meditation-studio"
    assert [(p["name"], p["source"]) for p in market["plugins"]] == [("meditation-studio", "./")]


SKILLS_NEEDING_FORMATS = ["process-recording", "build-course"]


@pytest.mark.parametrize("name", SKILLS_NEEDING_FORMATS)
def test_skill_ships_its_own_format_reference(name):
    """An installed or copied skill runs outside this repo, so it reads the spec from its own folder."""
    folder = ROOT / "skills" / name
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    assert "docs/FORMATS.md" not in text
    assert "references/FORMATS.md" in text
    shipped = folder / "references" / "FORMATS.md"
    assert shipped.read_bytes() == (ROOT / "docs" / "FORMATS.md").read_bytes()


def test_readme_says_the_key_is_needed_to_transcribe():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "needed only to voice" not in text
    assert "transcribe" in text.split("## Setup", 1)[1].split("## ", 1)[0]
