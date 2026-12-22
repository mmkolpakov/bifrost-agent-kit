#!/usr/bin/env python3
"""Multi-user Agent Skills sync for Codex & Claude Code (zero external deps).

Reads a declarative skills.lock (system-wide /usr/local/share/ai-skills/skills.lock
if present, otherwise ~/.local/share/ai/skills.lock) and symlinks only the current
user's opted-in profiles/skills (~/.config/ai/skills-profile.json) into
~/.codex/skills and ~/.claude/skills.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_SCHEMA_HDR_RE = re.compile(r"^#\s*schema_version\s*=\s*(\d+)(?:\s*(?:#.*)?)?$")
LOCK_SCHEMA_VERSION = 1

SHARED_ROOT = Path(os.environ.get("AI_SKILLS_SHARED_DIR", "/usr/local/share/ai-skills"))
LOCAL_ROOT = Path(os.path.expanduser("~/.local/share/ai"))
PROFILE_PATH = Path(os.path.expanduser("~/.config/ai/skills-profile.json"))
DEFAULT_TARGETS = [
    Path(os.path.expanduser("~/.codex/skills")),
    Path(os.path.expanduser("~/.claude/skills")),
]
OPTIONAL_TARGET_PARENTS = [
    (Path(os.path.expanduser("~/.gemini/config")), Path(os.path.expanduser("~/.gemini/config/skills"))),
]


def resolve_default_targets() -> list[Path]:
    targets = list(DEFAULT_TARGETS)
    for parent, tdir in OPTIONAL_TARGET_PARENTS:
        if parent.is_dir() and tdir not in targets:
            targets.append(tdir)
    return targets


def resolve_paths(lock_arg: str | None, store_arg: str | None) -> tuple[Path, Path]:
    if lock_arg:
        lock = Path(os.path.expanduser(lock_arg))
    elif (SHARED_ROOT / "skills.lock").is_file():
        lock = SHARED_ROOT / "skills.lock"
    else:
        lock = LOCAL_ROOT / "skills.lock"

    if store_arg:
        store = Path(os.path.expanduser(store_arg))
    elif (SHARED_ROOT / "packs").is_dir():
        store = SHARED_ROOT / "packs"
    else:
        store = LOCAL_ROOT / "skills"
    return lock, store


def parse_lock(lock_path: Path) -> list[dict]:
    if not lock_path.is_file():
        raise SystemExit(f"Lockfile not found: {lock_path}")
    rows: list[dict] = []
    for line in lock_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            m = _SCHEMA_HDR_RE.match(s)
            if m:
                sv = int(m.group(1))
                if sv < 1 or sv > LOCK_SCHEMA_VERSION:
                    raise SystemExit(
                        f"Unsupported skills.lock schema_version={sv} (max supported: {LOCK_SCHEMA_VERSION}): {lock_path}"
                    )
            continue
        parts = s.split("\t")
        if len(parts) < 4:
            raise SystemExit(f"Malformed lockfile row: {line}")
        pack, profile, url, sha = parts[0], parts[1], parts[2], parts[3]
        subdir = parts[4] if len(parts) > 4 and parts[4] else "skills"
        flt = parts[5] if len(parts) > 5 and parts[5] else "*"
        if not _SAFE_SEGMENT_RE.match(pack) or pack in (".", ".."):
            raise SystemExit(f"Unsafe pack name in lockfile: {pack!r}")
        if any(seg in ("", ".", "..") or not _SAFE_SEGMENT_RE.match(seg) for seg in subdir.split("/")):
            raise SystemExit(f"Unsafe skills_subdir in lockfile: {subdir!r}")
        if not _SHA_RE.match(sha):
            raise SystemExit(f"Invalid commit SHA in lockfile for {pack}: {sha!r}")
        allow = None if flt == "*" else [x.strip() for x in flt.split(",") if x.strip()]
        if allow is not None:
            for sname in allow:
                if not _SAFE_SEGMENT_RE.match(sname) or sname in (".", ".."):
                    raise SystemExit(f"Unsafe skill name in lockfile: {sname!r}")
        rows.append(
            {
                "pack": pack,
                "profile": profile,
                "url": url,
                "sha": sha,
                "subdir": subdir,
                "allow": allow,
            }
        )
    return rows


def load_profile(path: Path) -> dict:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "profiles": list(data.get("profiles") or []),
                    "enable": list(data.get("enable") or []),
                    "disable": list(data.get("disable") or []),
                }
        except Exception:
            pass
    return {"profiles": [], "enable": [], "disable": []}


def save_profile(path: Path, prof: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(prof, indent=2) + "\n", encoding="utf-8")


def _verify_pinned_head(dest: Path, expected_sha: str) -> None:
    head = subprocess.run(
        ["git", "-C", str(dest), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if not head.lower().startswith(expected_sha.lower()):
        raise SystemExit(f"Pin verification failed for {dest}: HEAD={head}, expected={expected_sha}")


def ensure_packs(rows: list[dict], store: Path, offline: bool = False) -> None:
    seen: set[str] = set()
    store_writable = os.access(store if store.exists() else store.parent, os.W_OK)
    if store_writable:
        store.mkdir(parents=True, exist_ok=True)
    for r in rows:
        pack = r["pack"]
        if pack in seen:
            continue
        seen.add(pack)
        dest = store / pack
        if dest.is_dir():
            if not offline and store_writable and (dest / ".git").exists():
                head = subprocess.run(
                    ["git", "-C", str(dest), "rev-parse", "HEAD"],
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                if not head.lower().startswith(r["sha"].lower()):
                    rc = subprocess.run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", r["sha"]]).returncode
                    if rc != 0:
                        subprocess.run(["git", "-C", str(dest), "fetch", "origin"], check=True)
                    subprocess.run(["git", "-C", str(dest), "checkout", "--detach", r["sha"]], check=True)
                    _verify_pinned_head(dest, r["sha"])
            continue
        if offline:
            print(f"Warning: pack {pack} missing in {store} (--offline).", file=sys.stderr)
            continue
        if not store_writable:
            print(f"Warning: pack {pack} missing in read-only shared store {store}.", file=sys.stderr)
            continue
        subprocess.run(["git", "clone", "--depth", "1", r["url"], str(dest)], check=True)
        rc = subprocess.run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", r["sha"]]).returncode
        if rc != 0:
            subprocess.run(["git", "-C", str(dest), "fetch", "origin"], check=True)
        subprocess.run(["git", "-C", str(dest), "checkout", "--detach", r["sha"]], check=True)
        _verify_pinned_head(dest, r["sha"])


def discover_skills(rows: list[dict], store: Path) -> dict[str, dict]:
    catalog: dict[str, dict] = {}
    store_real = store.resolve()
    for r in rows:
        base = store / r["pack"] / r["subdir"]
        if not base.is_dir():
            continue
        names = r["allow"] if r["allow"] is not None else sorted(p.name for p in base.iterdir() if p.is_dir())
        for name in names:
            skill_dir = base / name
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue
            resolved = skill_dir.resolve()
            try:
                resolved.relative_to(store_real)
            except ValueError:
                print(f"Warning: skipping skill {name!r} escaping store root ({resolved}).", file=sys.stderr)
                continue
            if name in catalog and catalog[name]["path"] != resolved:
                print(
                    f"Warning: duplicate skill name {name!r} from pack {r['pack']} overrides {catalog[name]['pack']}.",
                    file=sys.stderr,
                )
            desc = ""
            for ln in skill_md.read_text(encoding="utf-8", errors="ignore").splitlines()[:15]:
                if ln.startswith("description:"):
                    desc = ln.split(":", 1)[1].strip().strip("\"'")[:90]
                    break
            catalog[name] = {
                "name": name,
                "pack": r["pack"],
                "profile": r["profile"],
                "path": resolved,
                "desc": desc,
            }
    custom_dir = store / "custom"
    if custom_dir.is_dir():
        for p in sorted(custom_dir.iterdir()):
            skill_md = p / "SKILL.md"
            if p.is_dir() and skill_md.is_file():
                resolved = p.resolve()
                try:
                    resolved.relative_to(store_real)
                except ValueError:
                    continue
                c_profile = "shared"
                c_desc = "Custom shared skill"
                lines = skill_md.read_text(encoding="utf-8", errors="ignore").splitlines()
                if lines and lines[0].strip() == "---":
                    for ln in lines[1:30]:
                        if ln.strip() == "---":
                            break
                        if ln.startswith("profile:"):
                            val = ln.split(":", 1)[1].strip().strip("\"'")
                            if val and _SAFE_SEGMENT_RE.match(val):
                                c_profile = val
                        elif ln.startswith("description:"):
                            val = ln.split(":", 1)[1].strip().strip("\"'")[:90]
                            if val:
                                c_desc = val
                catalog[p.name] = {
                    "name": p.name,
                    "pack": "custom",
                    "profile": c_profile,
                    "path": resolved,
                    "desc": c_desc,
                }
    return catalog


def selected_skills(catalog: dict[str, dict], prof: dict) -> dict[str, dict]:
    active_profiles = set(prof.get("profiles") or [])
    enabled_explicit = set(prof.get("enable") or [])
    disabled = set(prof.get("disable") or [])
    out: dict[str, dict] = {}
    for name, meta in catalog.items():
        if name in disabled:
            continue
        if meta["profile"] in active_profiles or name in enabled_explicit:
            out[name] = meta
    return out


def is_managed_link(link: Path, managed_roots: list[Path]) -> bool:
    if not link.is_symlink():
        return False
    try:
        target = Path(os.readlink(link))
        if not target.is_absolute():
            target = (link.parent / target).resolve()
        for root in managed_roots:
            try:
                target.relative_to(root)
                return True
            except ValueError:
                continue
    except OSError:
        return False
    return False


def sync_targets(selected: dict[str, dict], targets: list[Path], managed_roots: list[Path]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tdir in targets:
        tdir.mkdir(parents=True, exist_ok=True)
        for entry in list(tdir.iterdir()):
            if entry.name.startswith("."):
                continue
            if is_managed_link(entry, managed_roots) and entry.name not in selected:
                entry.unlink()
        for name, meta in sorted(selected.items()):
            dst = tdir / name
            if dst.exists() and not dst.is_symlink():
                print(f"Skipping unmanaged directory {dst}", file=sys.stderr)
                continue
            if dst.is_symlink():
                if Path(os.readlink(dst)) == meta["path"]:
                    continue
                dst.unlink()
            dst.symlink_to(meta["path"])
        counts[str(tdir)] = sum(1 for p in tdir.iterdir() if not p.name.startswith(".") and (p / "SKILL.md").is_file())
    return counts


def export_shared(lock_path: Path, store: Path, dest_dir: Path) -> None:
    packs_dest = dest_dir / "packs"
    packs_dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(lock_path, dest_dir / "skills.lock")
    os.chmod(dest_dir / "skills.lock", 0o644)
    for item in store.iterdir():
        if not item.is_dir():
            continue
        dst = packs_dest / item.name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(item, dst, ignore=shutil.ignore_patterns(".git"))
    for root, dirs, files in os.walk(dest_dir):
        os.chmod(root, 0o755)
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o755)
        for f in files:
            p = os.path.join(root, f)
            mode = 0o755 if os.access(p, os.X_OK) else 0o644
            os.chmod(p, mode)
    print(f"Exported world-readable shared skills store to {dest_dir} (run with sudo for /usr/local/share/ai-skills).")


def main() -> int:
    ap = argparse.ArgumentParser(description="Multi-user Agent Skills sync for Codex & Claude Code.")
    ap.add_argument("--lock", help="Path to skills.lock")
    ap.add_argument("--store", help="Path to skill packs directory")
    ap.add_argument("--profile-file", default=str(PROFILE_PATH), help="User opt-in profile JSON")
    ap.add_argument("--targets", help="Comma-separated target skill dirs (default: ~/.codex/skills,~/.claude/skills)")
    ap.add_argument("--profiles", help="Set user active profiles (comma-separated, e.g. dev,research,math or 'none')")
    ap.add_argument("--enable", action="append", default=[], help="Enable individual skill for this user")
    ap.add_argument("--disable", action="append", default=[], help="Disable individual skill for this user")
    ap.add_argument("--list", action="store_true", help="List available skills and current user status")
    ap.add_argument("--offline", action="store_true", help="Do not clone/fetch from git")
    ap.add_argument("--export-shared", metavar="DIR", help="Export packs + skills.lock with 0755/0644 for multi-user sharing")
    args = ap.parse_args()

    lock_path, store = resolve_paths(args.lock, args.store)
    rows = parse_lock(lock_path)
    ensure_packs(rows, store, offline=args.offline)

    if args.export_shared:
        export_shared(lock_path, store, Path(os.path.expanduser(args.export_shared)))
        return 0

    prof_path = Path(os.path.expanduser(args.profile_file))
    prof = load_profile(prof_path)
    changed = False
    if args.profiles is not None:
        if args.profiles.strip().lower() in ("", "none"):
            prof["profiles"] = []
        else:
            prof["profiles"] = [p.strip() for p in args.profiles.split(",") if p.strip()]
        changed = True
    for s in args.enable:
        if s not in prof["enable"]:
            prof["enable"].append(s)
        if s in prof["disable"]:
            prof["disable"].remove(s)
        changed = True
    for s in args.disable:
        if s not in prof["disable"]:
            prof["disable"].append(s)
        if s in prof["enable"]:
            prof["enable"].remove(s)
        changed = True
    if changed:
        save_profile(prof_path, prof)

    catalog = discover_skills(rows, store)
    sel = selected_skills(catalog, prof)

    if args.list:
        print(f"Lock:    {lock_path}")
        print(f"Store:   {store}")
        print(f"Profile: {prof_path} -> profiles={prof['profiles']} enable={prof['enable']} disable={prof['disable']}")
        print()
        for name, meta in sorted(catalog.items(), key=lambda kv: (kv[1]["profile"], kv[0])):
            mark = "ON " if name in sel else "off"
            print(f"[{mark}] {meta['profile']:<9} {meta['pack']:<12} {name:<30} {meta['desc']}")
        return 0

    targets = (
        [Path(os.path.expanduser(t.strip())) for t in args.targets.split(",") if t.strip()]
        if args.targets
        else resolve_default_targets()
    )
    managed_roots = [store.resolve(), (LOCAL_ROOT / "skills").resolve(), (SHARED_ROOT / "packs").resolve()]
    counts = sync_targets(sel, targets, managed_roots)
    summary = ", ".join(f"{k}={v}" for k, v in counts.items())
    print(f"Synced {len(sel)} skills (profiles={prof['profiles'] or ['none']}) from {store} -> {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
