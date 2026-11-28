#!/usr/bin/env python3
"""skillmgr - minimal, stateless manager for a shared agent skill store.

Layout this tool expects:
  store   ~/.agent-skills-repo/skills   the only real copy of every skill
  mounts  ~/.agents/skills              link -> store   (Codex, Antigravity)
          ~/.claude/skills              link -> store   (Claude Code)
          ~/.gemini/config/skills       link -> store   (Antigravity global)
  codex   ~/.codex/skills               real dir, keeps only .system

Windows uses NTFS junctions (no admin needed); macOS uses symlinks.

Commands:
  link     make every mount point at the store (never deletes: renames aside)
  doctor   read-only health check
  adopt    move skills that landed in a client dir into the store

Run with Python 3:  python3 skillmgr.py doctor   (Windows: py -3 skillmgr.py doctor)
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
REPO = HOME / ".agent-skills-repo"
STORE = REPO / "skills"
MOUNTS = [
    HOME / ".agents" / "skills",
    HOME / ".claude" / "skills",
    HOME / ".gemini" / "config" / "skills",
]
CODEX_SKILLS = HOME / ".codex" / "skills"
SYSTEM_DIR = ".system"
BIG_FILE_MB = 5.0
IS_WINDOWS = os.name == "nt"


def is_link(p: Path) -> bool:
    """True for junctions and symlinks alike.

    On Windows a junction reports is_symlink() == False, so it has to be
    checked with os.path.isjunction() (Python 3.12+). os.path.isjunction does
    not exist on POSIX, hence the hasattr guard.
    """
    if hasattr(os.path, "isjunction") and os.path.isjunction(p):
        return True
    return os.path.islink(p)


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def move_aside(p: Path) -> Path:
    """Rename p out of the way. Never recurses, so links are never followed."""
    bak = p.with_name(f"{p.name}.bak-{stamp()}")
    p.rename(bak)
    return bak


def make_link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.symlink(target, link, target_is_directory=True)


def remove_link(link: Path) -> None:
    """Remove the link itself, never the target."""
    if IS_WINDOWS and hasattr(os.path, "isjunction") and os.path.isjunction(link):
        os.rmdir(link)  # RemoveDirectoryW drops the reparse point only
    else:
        os.unlink(link)


def link(args: argparse.Namespace) -> int:
    if not STORE.is_dir():
        print(f"error: store not found: {STORE}")
        return 2
    for mount in MOUNTS:
        if is_link(mount):
            if mount.resolve() == STORE.resolve():
                print(f"ok       {mount} -> store")
                continue
            moved = move_aside(mount)
            print(f"retarget {mount}: wrong target, moved to {moved.name}")
            make_link(mount, STORE)
            continue
        if mount.exists():
            moved = move_aside(mount)
            print(f"replace  {mount}: was a real directory, moved to {moved.name}")
            make_link(mount, STORE)
            continue
        make_link(mount, STORE)
        print(f"create   {mount} -> store")
    print("done. run 'doctor' to verify.")
    return 0


def doctor(args: argparse.Namespace) -> int:
    problems = 0
    print(f"store: {STORE}")
    if not STORE.is_dir():
        print("  FAIL store missing")
        return 1
    skills = sorted(p.name for p in STORE.iterdir() if p.is_dir() and not is_link(p))
    print(f"  {len(skills)} skills")

    for mount in MOUNTS:
        if not is_link(mount):
            print(f"  FAIL {mount} is not a link")
            problems += 1
        elif mount.resolve() != STORE.resolve():
            print(f"  FAIL {mount} -> {mount.resolve()} (expected store)")
            problems += 1
        else:
            print(f"  ok   {mount}")

    if CODEX_SKILLS.is_dir():
        extra = [p.name for p in CODEX_SKILLS.iterdir() if p.is_dir() and p.name != SYSTEM_DIR]
        if extra:
            print(f"  WARN {CODEX_SKILLS} holds {len(extra)} stray skill(s): {', '.join(extra[:5])}")
            print("       run: skillmgr.py adopt")
            problems += 1
        else:
            print(f"  ok   {CODEX_SKILLS} holds only {SYSTEM_DIR}")

    missing_skill_md = [n for n in skills if not (STORE / n / "SKILL.md").is_file()]
    if missing_skill_md:
        print(f"  WARN no SKILL.md in: {', '.join(missing_skill_md)}")
        problems += 1

    mismatched = []
    for name in skills:
        skill_md = STORE / name / "SKILL.md"
        if not skill_md.is_file():
            continue
        head = skill_md.read_text(encoding="utf-8", errors="replace")[:400]
        for line in head.splitlines():
            if line.startswith("name:"):
                declared = line.split(":", 1)[1].strip().strip("\"'")
                if declared and declared != name:
                    mismatched.append(f"{name} (declares {declared})")
                break
    if mismatched:
        print(f"  WARN frontmatter name mismatch: {', '.join(mismatched)}")
        problems += 1

    big = []
    for path in STORE.rglob("*"):
        if path.is_file() and not is_link(path) and path.stat().st_size > BIG_FILE_MB * 1024 * 1024:
            big.append(f"{path.relative_to(STORE)} ({path.stat().st_size / 1048576:.1f} MB)")
    if big:
        print(f"  WARN large runtime artifacts (consider .gitignore): {', '.join(big[:5])}")

    legacy = HOME / ".cc-switch" / "skills"
    if legacy.exists():
        print(f"  WARN {legacy} exists - a copy-based skill manager may have re-created it")
        problems += 1

    print("healthy" if problems == 0 else f"{problems} issue(s)")
    return 0 if problems == 0 else 1


def adopt(args: argparse.Namespace) -> int:
    if not STORE.is_dir():
        print(f"error: store not found: {STORE}")
        return 2
    if not CODEX_SKILLS.is_dir():
        print(f"nothing to do: {CODEX_SKILLS} missing")
        return 0
    moved = 0
    for entry in sorted(CODEX_SKILLS.iterdir()):
        if not entry.is_dir() or entry.name == SYSTEM_DIR:
            continue
        target = STORE / entry.name
        if target.exists():
            print(f"skip {entry.name}: already in store")
            continue
        entry.rename(target)
        print(f"adopt {entry.name}")
        moved += 1
    print(f"adopted {moved} skill(s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="manage a shared agent skill store")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("link", help="point every mount at the store")
    sub.add_parser("doctor", help="read-only health check")
    sub.add_parser("adopt", help="move stray skills from ~/.codex/skills into the store")
    args = parser.parse_args(argv)
    return {"link": link, "doctor": doctor, "adopt": adopt}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
