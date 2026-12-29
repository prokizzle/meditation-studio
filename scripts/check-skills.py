#!/usr/bin/env python3
"""Check the skills folder: frontmatter, forbidden names, and tool names the server defines.

Run `python scripts/check-skills.py` from anywhere; exits 1 and prints one line per problem.

Forbidden names are not stored in this repo. They come from the MEDITATION_STUDIO_FORBIDDEN
environment variable or from a git-ignored `.forbidden-names` file at the repo root. Each entry
is a case-insensitive regular expression; entries are separated by commas or new lines, and lines
starting with `#` are comments. With neither source present, the forbidden-name check is skipped
and a notice is printed. CI passes the list from a repository secret.
"""
import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Public plugin and server names a skill must not send anyone to. Based on
# claude-code-plugins/scripts/check-skills.mjs (REMOVED_NAMES); names that must not appear in a
# public repo at all belong in the external forbidden-names list instead (see the module docstring).
THIRD_PARTY_MCP_NAMES = (
    r"premium-(?:core|ios|android|web|mobile|ipad|macos|watch|tvos|nextjs|astro)",
    r"marketing-skills",
    r"rooks",
    r"font-tools",
    r"ios-to-android-port",
    r"knowledge-graph",
    r"better-icons",
    r"vibe-check",
    r"auggie",
    r"mem0",
    r"bedrock-image",
)
THIRD_PARTY_RE = re.compile(r"\b(?:" + "|".join(THIRD_PARTY_MCP_NAMES) + r")\b", re.IGNORECASE)
FORBIDDEN_ENV = "MEDITATION_STUDIO_FORBIDDEN"
FORBIDDEN_FILE = ".forbidden-names"
TOOL_REF_RES = (
    re.compile(r"`([A-Za-z_][\w]*)`\s+tool\b"),
    re.compile(r"\btool\s+`([A-Za-z_][\w]*)`"),
)
TEXT_SUFFIXES = {".md", ".json", ".py", ".sh", ".yml", ".yaml", ".toml", ".txt"}


def parse_forbidden_names(text):
    """Split a comma- or newline-separated list into entries, dropping blanks and `#` comments."""
    entries = []
    for line in text.splitlines():
        if line.strip().startswith("#"):
            continue
        entries.extend(part.strip() for part in line.split(",") if part.strip())
    return tuple(entries)


def load_forbidden_names(root=ROOT, environ=None):
    """Forbidden-name patterns from the environment variable, else the git-ignored file, else none."""
    environ = os.environ if environ is None else environ
    from_env = environ.get(FORBIDDEN_ENV, "")
    if from_env.strip():
        return parse_forbidden_names(from_env)
    path = Path(root) / FORBIDDEN_FILE
    if path.is_file():
        return parse_forbidden_names(path.read_text(encoding="utf-8"))
    return ()


def forbidden_regex(names):
    """One case-insensitive regex for all patterns, or None when there are none."""
    if not names:
        return None
    try:
        return re.compile("|".join(f"(?:{name})" for name in names), re.IGNORECASE)
    except re.error as err:
        raise ValueError(f"invalid forbidden-name pattern: {err}") from None


def server_tool_names(root=ROOT):
    """Names of the functions the server registers with its `@tool()` decorator."""
    tree = ast.parse((Path(root) / "src" / "meditation_studio" / "server.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and getattr(dec.func, "id", None) == "tool":
                    names.add(node.name)
    return names


def _frontmatter(text):
    match = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    if not match:
        return None
    fields = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            fields[key.strip()] = value.strip()
    return fields


def _check_skill_md(path, folder):
    rel = f"skills/{folder}/SKILL.md"
    text = path.read_text(encoding="utf-8")
    fields = _frontmatter(text)
    if fields is None:
        return [f"{rel}: missing frontmatter"]
    problems = [f"{rel}: frontmatter lacks {key}" for key in ("name", "description") if not fields.get(key)]
    if fields.get("name") and fields["name"] != folder:
        problems.append(f"{rel}: name '{fields['name']}' does not match folder '{folder}'")
    return problems


def _check_text(path, rel, forbidden_re):
    text = path.read_text(encoding="utf-8")
    problems = []
    if forbidden_re is not None:
        problems.extend(f"{rel}: forbidden name '{m.group(0)}'" for m in forbidden_re.finditer(text))
    for match in THIRD_PARTY_RE.finditer(text):
        problems.append(f"{rel}: third-party MCP server name '{match.group(0)}'")
    return problems


def _check_tools(path, rel, tool_names):
    text = path.read_text(encoding="utf-8")
    problems = []
    for regex in TOOL_REF_RES:
        for match in regex.finditer(text):
            if match.group(1) not in tool_names:
                problems.append(f"{rel}: names a tool the server does not define: {match.group(1)}")
    return problems


def check_skills(root=ROOT, tool_names=None, forbidden_names=None):
    """Return one message per problem; an empty list means the skills are valid.

    `forbidden_names` defaults to `load_forbidden_names(root)`; pass `()` to skip that check.
    """
    root = Path(root)
    if tool_names is None:
        tool_names = server_tool_names(root)
    if forbidden_names is None:
        forbidden_names = load_forbidden_names(root)
    forbidden_re = forbidden_regex(forbidden_names)
    skills = root / "skills"
    folders = sorted(p for p in skills.iterdir() if p.is_dir()) if skills.is_dir() else []
    if not folders:
        return ["no skills found"]
    problems = []
    for folder in folders:
        skill_md = folder / "SKILL.md"
        if not skill_md.is_file():
            problems.append(f"skills/{folder.name}: no SKILL.md")
        else:
            problems.extend(_check_skill_md(skill_md, folder.name))
        for path in sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix in TEXT_SUFFIXES):
            rel = path.relative_to(root).as_posix()
            problems.extend(_check_text(path, rel, forbidden_re))
            problems.extend(_check_tools(path, rel, tool_names))
    return problems


def main():
    try:
        forbidden_names = load_forbidden_names(ROOT)
        forbidden_regex(forbidden_names)
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if not forbidden_names:
        print(f"notice: forbidden-name check skipped; set {FORBIDDEN_ENV} or create {FORBIDDEN_FILE}",
              file=sys.stderr)
    problems = check_skills(ROOT, forbidden_names=forbidden_names)
    if problems:
        print(f"{len(problems)} problem(s):\n" + "\n".join(problems), file=sys.stderr)
        return 1
    print("ok: skills valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
