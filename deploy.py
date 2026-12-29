#!/usr/bin/env python3
"""deploy.py -- install this toolkit's skills into the live skills directory.

The repo is the source of truth; the live skills directory (``~/.lmstudio/skills``
by default) is the *install target*. Running this script mirrors each skill
folder under ``skills/`` into the install directory and (by default) tags the
current commit as a release, so the live skill always maps to a known commit.

Only this toolkit's own skill folders are touched; any other skills in the
install directory are left alone.

Usage:
    python deploy.py                     # deploy all skills, auto-bump the patch version
    python deploy.py --dry-run           # preview the changes without applying them
    python deploy.py --bump minor        # bump minor instead of patch
    python deploy.py --tag v1.0.0        # use a specific tag name
    python deploy.py --skills comiclife-text   # deploy only the named skill(s)
    python deploy.py --no-tag            # install without creating a git tag
    python deploy.py --skills-dir /dir   # install into a different directory
"""

import argparse
import filecmp
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
SKILLS_SRC = REPO_ROOT / "skills"
DEFAULT_INSTALL_DIR = Path.home() / ".lmstudio" / "skills"
SEMVER_RE = re.compile(r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")


def git(*args, cwd=REPO_ROOT):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)


def is_git_repo():
    return git("rev-parse", "--is-inside-work-tree").returncode == 0


def tree_clean():
    r = git("status", "--porcelain")
    return r.returncode == 0 and r.stdout.strip() == ""


def all_tags():
    return set(git("tag", "--list").stdout.split())


def next_tag(bump):
    semvers = []
    for t in all_tags():
        m = SEMVER_RE.match(t)
        if m:
            semvers.append((int(m["major"]), int(m["minor"]), int(m["patch"])))
    if not semvers:
        # First release: v0.1.0 (or v1.0.0 when explicitly asking for a major).
        return "v1.0.0" if bump == "major" else "v0.1.0"
    major, minor, patch = max(semvers)
    if bump == "major":
        return "v%d.0.0" % (major + 1)
    if bump == "minor":
        return "v%d.%d.0" % (major, minor + 1)
    return "v%d.%d.%d" % (major, minor, patch + 1)


def skill_folders(names=None):
    if not SKILLS_SRC.is_dir():
        sys.exit("error: no 'skills/' directory found under %s" % REPO_ROOT)
    folders = [p for p in sorted(SKILLS_SRC.iterdir())
               if p.is_dir() and (p / "SKILL.md").is_file()]
    if names is not None:
        folders = [p for p in folders if p.name in names]
        missing = set(names) - {p.name for p in folders}
        if missing:
            sys.exit("error: no such skill folder(s): %s" % ", ".join(sorted(missing)))
    if not folders:
        sys.exit("error: no skills found under %s" % SKILLS_SRC)
    return folders


def mirror(src: Path, dest: Path, dry_run: bool):
    """Mirror src into dest: add/update changed files, delete files no longer
    present, remove empty directories. Returns a dict of actions by category."""
    src_files = {f.relative_to(src).as_posix(): f
                 for f in src.rglob("*")
                 if f.is_file()
                 and "__pycache__" not in f.relative_to(src).parts
                 and not f.name.endswith(".pyc")}
    actions = {"created": [], "updated": [], "unchanged": [], "deleted": []}

    # Validate destination paths before anything is deleted or modified: a
    # directory sitting at a destination file path is a fatal conflict.
    if dest.exists():
        for rel in src_files:
            dfile = dest / rel
            if dfile.is_dir():
                sys.exit("error: %s exists and is a directory; remove it or "
                         "use a different --skills-dir" % dfile)

    if dest.exists():
        for f in dest.rglob("*"):
            if f.is_file():
                rel = f.relative_to(dest).as_posix()
                if rel not in src_files:
                    actions["deleted"].append(rel)
                    if not dry_run:
                        f.unlink()

    for rel, sfile in sorted(src_files.items()):
        dfile = dest / rel
        if not dfile.exists():
            actions["created"].append(rel)
            if not dry_run:
                dfile.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sfile, dfile)
        elif filecmp.cmp(str(sfile), str(dfile), shallow=False):
            actions["unchanged"].append(rel)
        else:
            actions["updated"].append(rel)
            if not dry_run:
                dfile.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sfile, dfile)

    if not dry_run and dest.exists():
        for d in sorted((p for p in dest.rglob("*") if p.is_dir()),
                        key=lambda p: len(p.parts), reverse=True):
            if d != dest and not any(d.iterdir()):
                d.rmdir()
    return actions


def main():
    ap = argparse.ArgumentParser(
        description="Deploy this toolkit's skills into the live skills directory.")
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_INSTALL_DIR,
                    help="Live skills directory (default: %(default)s)")
    ap.add_argument("--skills", nargs="*", default=None,
                    help="Deploy only these skill folder name(s) (default: all)")
    ap.add_argument("--tag", default=None, help="Exact git tag to create (default: auto-bump)")
    ap.add_argument("--bump", choices=["major", "minor", "patch"], default="patch",
                    help="Semver field to auto-bump (default: patch)")
    ap.add_argument("--no-tag", action="store_true", help="Install without creating a git tag")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="Deploy even with uncommitted changes in the working tree")
    ap.add_argument("--dry-run", action="store_true",
                    help="Preview actions without applying them")
    args = ap.parse_args()

    folders = skill_folders(args.skills)
    install_dir = args.skills_dir

    # -- release tag ----------------------------------------------------------
    tag = None
    sha = None
    if not args.no_tag:
        if not is_git_repo():
            sys.exit("error: not a git repository. Run from inside the repo, or pass --no-tag.")
        if not tree_clean() and not args.allow_dirty:
            if args.dry_run:
                print("warning: working tree is dirty; a real deploy would require "
                      "a clean tree (commit first) or --allow-dirty")
            else:
                sys.exit("error: working tree is dirty. Commit your changes first "
                         "(or pass --allow-dirty) so the tag points at a real commit.")
        tag = args.tag or next_tag(args.bump)
        if tag in all_tags():
            sys.exit("error: tag '%s' already exists. Use --tag to choose a different name." % tag)
        sha = git("rev-parse", "HEAD").stdout.strip()

    # -- mirror ---------------------------------------------------------------
    print("Deploying skills -> %s" % install_dir)
    if args.dry_run:
        print("[dry-run] no changes will be applied\n")
    if tag:
        print("Release tag: %s  (commit %s)\n" % (tag, (sha[:10] if sha else "?")))

    totals = {"created": 0, "updated": 0, "deleted": 0, "unchanged": 0}
    for src in folders:
        dest = install_dir / src.name
        if not args.dry_run:
            dest.mkdir(parents=True, exist_ok=True)
        actions = mirror(src, dest, args.dry_run)
        print("  %s/" % src.name)
        for key in ("created", "updated", "deleted"):
            for rel in actions[key]:
                print("    %-9s %s" % (key, rel))
                totals[key] += 1
        if not (actions["created"] or actions["updated"] or actions["deleted"]):
            print("    %-9s %d file(s)" % ("unchanged", len(actions["unchanged"])))
        totals["unchanged"] += len(actions["unchanged"])
        print()

    verb = "would deploy" if args.dry_run else "deployed"
    print("%s: %d created, %d updated, %d deleted, %d unchanged" % (
        verb, totals["created"], totals["updated"], totals["deleted"], totals["unchanged"]))
    if tag and not args.dry_run:
        # Tag only after a successful mirror, so a release tag never points at
        # skills that were not actually installed.
        r = git("tag", tag)
        if r.returncode != 0:
            sys.exit("error creating tag '%s': %s" % (tag, r.stderr.strip()))
        print("Created release tag: %s  (push it with: git push && git push --tags)" % tag)


if __name__ == "__main__":
    main()
