"""Persistent GitHub pre-release staging for morning pre-rendered daily episodes.

Stores `episode.mp4` + `episode.json` under an immutable per-race tag `prerender-s<season>-r<race>`
(never mutating `state/*.json`). The 6:30 PM IST publisher downloads and verifies the staged bundle
against the current `state/season_state.json` SHA-256 hash before publishing, falls back to a live
render if missing/stale, and deletes the pre-release after Step D commits.

Security:
- Strict allow-list validation on release tags (`^prerender-s[0-9]{1,4}-r[0-9]{1,3}$`) and repo slug.
- `subprocess.run` argv list only (never `shell=True`); redacted error messages; no tokens logged.
- Download destination verified to stay within the target directory (no path traversal).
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
from typing import Any

from src.publish.alerts import redact
from src.publish.schedule import read_season_info

_SAFE_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SAFE_PRERENDER_TAG = re.compile(r"^prerender-s[0-9]{1,4}-r[0-9]{1,3}$")
REQUIRED_ASSETS = ("episode.mp4", "episode.json")
MAX_BYTES = 256 * 1024 * 1024


class PrerenderError(RuntimeError):
    """Redacted pre-render staging error."""


def prerender_tag(season: int, race: int) -> str:
    tag = f"prerender-s{int(season)}-r{int(race)}"
    if not _SAFE_PRERENDER_TAG.match(tag):
        raise ValueError(f"invalid prerender tag: {tag!r}")
    return tag


def validate_tag(tag: str) -> str:
    clean = str(tag or "").strip()
    if not _SAFE_PRERENDER_TAG.match(clean):
        raise ValueError(f"invalid prerender tag: {clean!r}")
    return clean


def _gh_context() -> tuple[str, str, dict[str, str]] | None:
    gh = shutil.which("gh")
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    pat = (os.environ.get("GH_TOKEN") or os.environ.get("GH_PAT") or "").strip()
    if not gh or not repo or not pat or not _SAFE_REPO.match(repo):
        return None
    return gh, repo, {**os.environ, "GH_TOKEN": pat}


def has_prerender_release(tag: str) -> bool:
    """Returns True if GitHub pre-release `tag` exists and contains both `episode.mp4` and `episode.json`."""
    try:
        clean = validate_tag(tag)
    except ValueError:
        return False
    ctx = _gh_context()
    if ctx is None:
        return False
    gh, repo, env = ctx
    try:
        res = subprocess.run(
            [gh, "release", "view", clean, "--repo", repo, "--json", "assets"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if res.returncode != 0:
        return False
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError:
        return False
    names = {str(a.get("name") or "") for a in (data.get("assets") or []) if isinstance(a, dict)}
    return all(req in names for req in REQUIRED_ASSETS)


def delete_prerender_release(tag: str) -> bool:
    """Deletes pre-render GitHub pre-release `tag` and its git tag (idempotent, best-effort)."""
    try:
        clean = validate_tag(tag)
    except ValueError:
        return False
    ctx = _gh_context()
    if ctx is None:
        return False
    gh, repo, env = ctx
    try:
        res = subprocess.run(
            [gh, "release", "delete", clean, "--repo", repo, "--yes", "--cleanup-tag"],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def upload_prerender_release(tag: str, mp4: Path, meta_json: Path, force: bool = False) -> str:
    """Uploads `episode.mp4` and `episode.json` to GitHub pre-release `tag`."""
    clean = validate_tag(tag)
    ctx = _gh_context()
    if ctx is None:
        raise PrerenderError("gh CLI, GH_TOKEN, and valid GITHUB_REPOSITORY are required for pre-render upload")
    mp4_p = mp4.resolve()
    json_p = meta_json.resolve()
    if not mp4_p.is_file() or not (0 < mp4_p.stat().st_size <= MAX_BYTES):
        raise PrerenderError("pre-rendered episode.mp4 missing or size out of bounds")
    if not json_p.is_file() or json_p.stat().st_size <= 0:
        raise PrerenderError("pre-rendered episode.json missing or empty")
    if mp4_p.name != "episode.mp4" or json_p.name != "episode.json":
        raise PrerenderError("pre-render assets must be named episode.mp4 and episode.json")

    if force:
        delete_prerender_release(clean)

    gh, repo, env = ctx
    notes = f"Morning pre-rendered ToonToonCastle episode (`{clean}`). Auto-deleted once published at 6:30 PM IST."
    res = subprocess.run(
        [
            gh, "release", "create", clean, str(mp4_p), str(json_p),
            "--repo", repo, "--prerelease", "--title", clean, "--notes", notes,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if res.returncode != 0:
        detail = redact(" ".join((res.stderr or res.stdout or "").split()))[:180]
        raise PrerenderError(f"pre-render release upload failed (exit {res.returncode}: {detail})")
    return clean


def download_prerender_release(tag: str, dest_dir: Path) -> tuple[Path, Path] | None:
    """Downloads `episode.mp4` and `episode.json` from pre-release `tag` into `dest_dir`."""
    clean = validate_tag(tag)
    if not has_prerender_release(clean):
        return None
    ctx = _gh_context()
    if ctx is None:
        return None
    gh, repo, env = ctx
    dest = dest_dir.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        res = subprocess.run(
            [
                gh, "release", "download", clean,
                "--repo", repo,
                "--dir", str(dest),
                "--pattern", "episode.mp4",
                "--pattern", "episode.json",
                "--clobber",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    mp4 = (dest / "episode.mp4").resolve()
    meta = (dest / "episode.json").resolve()
    if mp4.parent != dest or meta.parent != dest:
        return None
    if not mp4.is_file() or not meta.is_file() or mp4.stat().st_size <= 0 or meta.stat().st_size <= 0:
        return None
    return mp4, meta


def _scheduled_arena_for_day(day: int, config_path: Path | None = None) -> str | None:
    """Stdlib-only lookup of `scheduled_arenas` in config/settings.yaml (safe before pip install)."""
    cfg = config_path or (Path(__file__).resolve().parents[2] / "config" / "settings.yaml")
    if not cfg.is_file():
        return None
    in_block = False
    for raw in cfg.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not raw.startswith((" ", "\t")):
            in_block = line.strip() == "scheduled_arenas:"
            continue
        if in_block:
            m = re.match(r"^\s*(\d+)\s*:\s*([A-Za-z0-9_]+)\s*$", line)
            if m and int(m.group(1)) == int(day):
                return m.group(2)
    return None


def verify_staged_bundle(mp4: Path, state_dir: Path) -> tuple[bool, str, dict[str, Any] | None]:
    """Verifies a pre-rendered `(episode.mp4, episode.json)` bundle matches current `state/season_state.json`."""
    mp4_p = Path(mp4)
    meta_p = mp4_p.with_suffix(".json")
    if not mp4_p.is_file():
        return False, "staged mp4 not found", None
    size = mp4_p.stat().st_size
    if not (0 < size <= MAX_BYTES):
        return False, f"staged mp4 size out of bounds ({size} bytes)", None
    if not meta_p.is_file():
        return False, "staged json metadata not found", None
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"staged json unreadable ({type(exc).__name__})", None
    if not isinstance(meta, dict):
        return False, "staged json is not an object", None
    pending = meta.get("pending_state")
    upload_meta = meta.get("upload_metadata")
    if not isinstance(pending, dict) or not isinstance(upload_meta, dict):
        return False, "staged json missing pending_state or upload_metadata", None
    for req_key in ("next_state", "next_hof", "history_entry"):
        if req_key not in pending:
            return False, f"staged pending_state missing {req_key}", None
    for req_key in ("title", "description", "tags", "ig_caption"):
        if req_key not in upload_meta:
            return False, f"staged upload_metadata missing {req_key}", None

    cur_season, cur_race, _, cur_hash = read_season_info(state_dir)
    hist_entry = pending.get("history_entry") or {}
    staged_season = int(meta.get("season") or hist_entry.get("season") or 0)
    staged_race = int(meta.get("race") or hist_entry.get("race") or 0)
    if (staged_season, staged_race) != (cur_season, cur_race):
        return False, f"staged S{staged_season} R{staged_race} != current S{cur_season} R{cur_race}", None

    pre_meta = meta.get("prerender_meta") if isinstance(meta.get("prerender_meta"), dict) else {}
    staged_hash = str(pre_meta.get("state_hash") or "").strip()
    if not staged_hash or staged_hash != cur_hash:
        return False, "staged season_state.json hash mismatch (state changed since pre-render)", None

    # Invalidate stale pre-render if today's total_day has a pinned scheduled arena that doesn't match
    try:
        st_doc = json.loads((Path(state_dir) / "season_state.json").read_text(encoding="utf-8"))
        cur_day = int(st_doc.get("total_day") or cur_race)
    except (OSError, ValueError, TypeError):
        cur_day = cur_race
    sched_arena = _scheduled_arena_for_day(cur_day)
    staged_arena = str(hist_entry.get("arena") or "")
    if sched_arena and staged_arena != sched_arena:
        return False, f"staged arena {staged_arena!r} != scheduled arena {sched_arena!r} for day {cur_day}", None

    return True, f"verified S{cur_season} R{cur_race} ({size / 1e6:.1f} MB)", meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Manage pre-rendered daily episode GitHub pre-releases")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="check if current season/race pre-render release already exists")
    p_check.add_argument("--state-dir", default="state")

    p_up = sub.add_parser("upload", help="upload episode.mp4 + episode.json to prerender-sS-rR")
    p_up.add_argument("--mp4", required=True)
    p_up.add_argument("--state-dir", default="state")
    p_up.add_argument("--force", action="store_true")

    p_dl = sub.add_parser("download", help="download current prerender-sS-rR into --dest-dir if present")
    p_dl.add_argument("--dest-dir", required=True)
    p_dl.add_argument("--state-dir", default="state")

    p_del = sub.add_parser("delete", help="delete prerender-sS-rR release and tag")
    p_del.add_argument("--tag", required=True)

    a = ap.parse_args(argv)
    if a.cmd == "check":
        season, race, tag, _ = read_season_info(Path(a.state_dir))
        exists = has_prerender_release(tag)
        print(f"season={season}\nrace={race}\nprerender_tag={tag}\nexists={'true' if exists else 'false'}", flush=True)
        gh_out = (os.environ.get("GITHUB_OUTPUT") or "").strip()
        if gh_out:
            with Path(gh_out).open("a", encoding="utf-8") as fh:
                fh.write(f"season={season}\nrace={race}\nprerender_tag={tag}\nexists={'true' if exists else 'false'}\n")
        return 0

    if a.cmd == "upload":
        state_dir = Path(a.state_dir)
        mp4 = Path(a.mp4).resolve()
        ok, reason, _ = verify_staged_bundle(mp4, state_dir)
        if not ok:
            print(f"[PRERENDER FAIL] refusing to upload invalid bundle: {reason}", file=sys.stderr, flush=True)
            return 2
        _, _, tag, _ = read_season_info(state_dir)
        upload_prerender_release(tag, mp4, mp4.with_suffix(".json"), force=bool(a.force))
        print(f"[PRERENDER UPLOADED] release tag `{tag}` ({reason})", flush=True)
        return 0

    if a.cmd == "download":
        state_dir = Path(a.state_dir)
        _, _, tag, _ = read_season_info(state_dir)
        res = download_prerender_release(tag, Path(a.dest_dir))
        found = "false"
        mp4_out = ""
        if res is not None:
            mp4_p, _ = res
            ok, reason, _ = verify_staged_bundle(mp4_p, state_dir)
            if ok:
                found = "true"
                mp4_out = str(mp4_p)
                print(f"[PRERENDER READY] `{tag}` -> {mp4_p} ({reason})", flush=True)
            else:
                print(f"[PRERENDER STALE] `{tag}` discarded: {reason} (will render fresh)", flush=True)
        else:
            print(f"[PRERENDER MISS] no release `{tag}` found (will render fresh)", flush=True)
        gh_out = (os.environ.get("GITHUB_OUTPUT") or "").strip()
        if gh_out:
            with Path(gh_out).open("a", encoding="utf-8") as fh:
                fh.write(f"has_staged={found}\nstaged_mp4={mp4_out}\nprerender_tag={tag}\n")
        return 0

    if a.cmd == "delete":
        deleted = delete_prerender_release(a.tag)
        print(f"[PRERENDER DELETE] `{a.tag}`: {deleted}", flush=True)
        return 0

    return 0


__all__ = [
    "PrerenderError",
    "delete_prerender_release",
    "download_prerender_release",
    "has_prerender_release",
    "prerender_tag",
    "upload_prerender_release",
    "validate_tag",
    "verify_staged_bundle",
]


if __name__ == "__main__":
    sys.exit(main())
