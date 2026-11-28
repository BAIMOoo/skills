#!/usr/bin/env python3
"""Validate skill structure, local links, syntax, and skill-level script modes."""

from __future__ import annotations

import re
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import yaml


ROOT = Path(__file__).resolve().parents[1]
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
IGNORED_SCHEMES = (
    "http://",
    "https://",
    "mailto:",
    "codex://",
    "file:",
    "app:",
)


def fail(errors: list[str], path: Path, message: str) -> None:
    errors.append(f"{path.relative_to(ROOT)}: {message}")


def skill_directories() -> list[Path]:
    return sorted(
        path
        for path in ROOT.iterdir()
        if path.is_dir()
        and not path.name.startswith(".")
        and (path / "SKILL.md").is_file()
    )


def validate_frontmatter(skill: Path, errors: list[str]) -> None:
    path = skill / "SKILL.md"
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
    if not match:
        fail(errors, path, "missing YAML frontmatter")
        return
    try:
        frontmatter = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        fail(errors, path, f"invalid YAML frontmatter: {exc}")
        return
    if not isinstance(frontmatter, dict):
        fail(errors, path, "frontmatter must be a mapping")
        return
    name = frontmatter.get("name")
    description = frontmatter.get("description")
    if not isinstance(name, str) or not name.strip():
        fail(errors, path, "frontmatter.name must be a non-empty string")
    elif not SKILL_NAME_RE.fullmatch(name) or len(name) > 64:
        fail(errors, path, "frontmatter.name must be lowercase hyphen-case, at most 64 chars")
    elif name != skill.name:
        fail(errors, path, f"frontmatter.name {name!r} must match directory {skill.name!r}")
    if not isinstance(description, str) or not description.strip():
        fail(errors, path, "frontmatter.description must be a non-empty string")
    elif any(char in description for char in "<>") or len(description) > 1024:
        fail(errors, path, "frontmatter.description has invalid characters or exceeds 1024 chars")
    if not text.startswith("---\n"):
        fail(errors, path, "frontmatter must be the first content")


def validate_markdown_links(errors: list[str]) -> None:
    for path in ROOT.rglob("*.md"):
        if ".git" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for raw_target in MARKDOWN_LINK_RE.findall(text):
            target = raw_target.strip().strip("<>")
            if not target or target.startswith("#") or target.startswith(IGNORED_SCHEMES):
                continue
            if target.startswith("/") or "<" in target or ">" in target:
                continue
            target = target.split("#", 1)[0].split("?", 1)[0]
            if not target:
                continue
            resolved = (path.parent / unquote(target)).resolve()
            try:
                resolved.relative_to(ROOT)
            except ValueError:
                fail(errors, path, f"local link escapes repository: {raw_target}")
                continue
            if not resolved.exists():
                fail(errors, path, f"broken local link: {raw_target}")


def first_line_of(path: Path) -> str:
    with path.open(encoding="utf-8", errors="replace") as handle:
        return handle.readline()


def validate_scripts(errors: list[str]) -> None:
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        if path.suffix == ".py":
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
            except SyntaxError as exc:
                fail(errors, path, f"Python syntax error: {exc}")
            continue

        shell_cmd: list[str] | None = None
        if path.suffix == ".sh":
            first_line = first_line_of(path)
            if first_line.startswith("#!") and re.search(r"(?:/|\s)sh(?:\s|$)", first_line) and "bash" not in first_line:
                shell_cmd = ["sh", "-n", str(path)]
            else:
                shell_cmd = ["bash", "-n", str(path)]
        elif path.suffix == "":
            first_line = first_line_of(path)
            if first_line.startswith("#!"):
                if "bash" in first_line:
                    shell_cmd = ["bash", "-n", str(path)]
                elif re.search(r"(?:/|\s)sh(?:\s|$)", first_line):
                    shell_cmd = ["sh", "-n", str(path)]

        if shell_cmd is not None:
            proc = subprocess.run(
                shell_cmd,
                text=True,
                capture_output=True,
            )
            if proc.returncode != 0:
                fail(errors, path, f"shell syntax error: {proc.stderr.strip()}")

    for skill in skill_directories():
        exec_dir = skill / "scripts"
        if not exec_dir.is_dir():
            continue
        for path in exec_dir.rglob("*"):
            if not path.is_file():
                continue
            if first_line_of(path).startswith("#!"):
                mode = path.stat().st_mode
                if not mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
                    fail(errors, path, "shebang script is not executable")


def main() -> int:
    errors: list[str] = []
    skills = skill_directories()
    if not skills:
        print("No skill directories found", file=sys.stderr)
        return 1
    for skill in skills:
        validate_frontmatter(skill, errors)
    validate_markdown_links(errors)
    validate_scripts(errors)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Validated {len(skills)} skills")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
