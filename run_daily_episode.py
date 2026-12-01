"""ToonToonCastle v4.5 Transactional Daily Episode Supervisor (`run_daily_episode.py`).

Enforces:
1. Same-Day Duplicate Guard: checks `state/episode_history.json` for today's UTC date (`YYYY-MM-DD`) with
   `published == True` and exits `0` immediately unless `--force-run` or `--dry-run` is passed.
2. Pre-Attempt State Snapshot: captures verbatim copies of `state/season_state.json`, `state/episode_history.json`,
   and `state/hall_of_fame.json` before simulation/rendering begins. `state/*.json` is NEVER modified until Step D.
3. Staged Safe Publish Order (Steps A -> B -> C -> D):
   - Step A: Simulate, render MP4, pass `ffprobe` audio/loudness gate + camera zoom gate (`--stage-only`).
   - Step B: Upload temp MP4 asset -> create Instagram Reels container -> poll until `FINISHED` (no `media_publish` yet).
   - Step C: Upload YouTube Short (`yt_video_id`) -> immediately call IG `media_publish`.
   - Step D: Delete temp IG GitHub Release/tag, atomically commit & push `state/*.json`, delete local `.mp4`.
4. Hard 10-Minute (`600s`) Watchdog & Full Rollback + Auto-Recreate (`MAX_ATTEMPTS = 2`):
   - Runs Steps A-C in an isolated process group (`start_new_session=True`) under a strict `600s` wall-clock timer.
   - On timeout OR error, `rollback_attempt()` kills lingering child processes (`ffmpeg`, `edge-tts`, workers),
     deletes local media, deletes any temp IG GitHub Release, deletes any partial YouTube upload (`videos.delete`),
     and restores `state/*.json` verbatim to the pre-attempt snapshot.
   - If `attempt == 1` fails, waits `15s` and launches `attempt == 2` from scratch with a fresh random seed.
   - If `attempt == 2` also fails, rolls back cleanly, leaves `state/*.json` untouched, and opens a GitHub Issue alert.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.publish import alerts, engage, instagram, prerender, schedule, validate, youtube  # noqa: E402
from src.state import league  # noqa: E402

STATE_DIR = ROOT / "state"
OUTPUT_DIR = ROOT / "output"
STATE_FILES = ("season_state.json", "episode_history.json", "hall_of_fame.json")
DEFAULT_TIMEOUT_S = 600.0
DEFAULT_RETRY_WAIT_S = 15.0
MAX_ATTEMPTS = 2
RELEASE_LEAD_BUFFER_S = 5.0
MAX_WORKER_RELEASE_WAIT_S = 660.0


def utc_today_str(now: dt.datetime | None = None) -> str:
    return schedule.utc_today_str(now)


def ist_today_str(now: dt.datetime | None = None) -> str:
    return schedule.ist_today_str(now)


def is_today_published(
    state_dir: Path = STATE_DIR,
    today_utc: str | None = None,
    today_ist: str | None = None,
) -> bool:
    """Returns True if `episode_history.json` already has a `published: true` entry for today (UTC or IST)."""
    day_utc = today_utc or utc_today_str()
    day_ist = today_ist if today_ist is not None else (None if today_utc is not None else ist_today_str())
    return schedule.is_day_published(state_dir, day_utc, day_ist)


def snapshot_state(state_dir: Path = STATE_DIR) -> dict[str, bytes | None]:
    snap: dict[str, bytes | None] = {}
    for name in STATE_FILES:
        p = state_dir / name
        snap[name] = p.read_bytes() if p.is_file() else None
    return snap


def restore_state_snapshot(snap: dict[str, bytes | None], state_dir: Path = STATE_DIR) -> None:
    """Atomically restores `state/*.json` verbatim to `snap` (`.tmp` + `os.replace`)."""
    state_dir.mkdir(parents=True, exist_ok=True)
    for name, data in snap.items():
        target = state_dir / name
        if data is None:
            if target.exists():
                target.unlink()
        else:
            tmp = state_dir / f".{name}.rollback.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, target)


def _write_manifest(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _terminate_process_group(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        proc.terminate()
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def _delete_local_media(out_mp4: Path, preserve_dry_run: bool = False) -> None:
    if preserve_dry_run:
        wav = out_mp4.with_suffix(".wav")
        if wav.exists():
            wav.unlink()
        return
    out_dir = out_mp4.parent
    if not out_dir.is_dir():
        return
    stem = out_mp4.stem
    for p in list(out_dir.iterdir()):
        if not p.is_file():
            continue
        if p.suffix.lower() in {".mp4", ".mov", ".wav", ".mp3", ".png", ".tmp"} or p.name.startswith(stem):
            try:
                p.unlink()
            except OSError:
                pass


def rollback_attempt(
    proc: subprocess.Popen[Any] | None,
    manifest_path: Path,
    out_mp4: Path,
    snap: dict[str, bytes | None],
    state_dir: Path = STATE_DIR,
    delete_yt_fn: Callable[[str], bool] = youtube.delete_video,
    cleanup_ig_fn: Callable[[str], bool] = instagram.cleanup_ephemeral_release_by_tag,
) -> dict[str, Any]:
    """Full transactional rollback on >600s timeout or fatal error:
    1. Kills lingering child process group (`ffmpeg`, `edge-tts`, workers).
    2. Deletes local `.mp4`, audio stems, and temp frame files.
    3. Deletes temporary GitHub Release/tag staged for Instagram Reels.
    4. Deletes partial YouTube Short upload if `yt_video_id` was created before completion.
    5. Restores `state/season_state.json`, `episode_history.json`, and `hall_of_fame.json` verbatim."""
    _terminate_process_group(proc)
    manifest = _read_manifest(manifest_path)
    stage = str(manifest.get("stage") or "init")

    _delete_local_media(out_mp4, preserve_dry_run=False)

    ig_tag = str(manifest.get("ig_release_tag") or "").strip()
    ig_cleaned = False
    if ig_tag:
        try:
            ig_cleaned = bool(cleanup_ig_fn(ig_tag))
            print(f"[ROLLBACK] deleted temp IG release tag `{ig_tag}`: {ig_cleaned}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[ROLLBACK WARN] IG temp release cleanup error ({type(exc).__name__})", flush=True)

    yt_vid = str(manifest.get("yt_video_id") or "").strip()
    yt_deleted = False
    if yt_vid and not manifest.get("both_published"):
        try:
            yt_deleted = bool(delete_yt_fn(yt_vid))
            print(f"[ROLLBACK] deleted partial YouTube upload `{yt_vid}`: {yt_deleted}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[ROLLBACK WARN] YouTube rollback delete error ({type(exc).__name__})", flush=True)

    restore_state_snapshot(snap, state_dir=state_dir)
    if manifest_path.exists():
        try:
            manifest_path.unlink()
        except OSError:
            pass
    return {
        "stage": stage,
        "ig_cleaned": ig_cleaned,
        "yt_deleted": yt_deleted,
    }


def _worker_execute(
    seed: int,
    out_mp4: Path,
    manifest_path: Path,
    dry_run: bool,
    privacy: str,
    brand_stills: bool,
    no_audio: bool = False,
    prerender_only: bool = False,
    staged_mp4: Path | None = None,
    release_at_utc: str | None = None,
) -> int:
    """Executes Steps A-C inside the watchdog-monitored child process group."""
    from src import main as ep_main

    manifest: dict[str, Any] = {"stage": "step_a_render", "seed": seed, "mp4": str(out_mp4)}
    _write_manifest(manifest_path, manifest)

    reused_staged = False
    if staged_mp4 is not None and not dry_run and not prerender_only:
        ok, reason, _ = prerender.verify_staged_bundle(staged_mp4, STATE_DIR)
        if ok:
            try:
                fails = validate.validate(str(staged_mp4))
            except (ValueError, FileNotFoundError, RuntimeError, subprocess.TimeoutExpired) as exc:
                fails = [str(exc)]
            if not fails:
                out_mp4.parent.mkdir(parents=True, exist_ok=True)
                if staged_mp4.resolve() != out_mp4.resolve():
                    shutil.copy2(staged_mp4, out_mp4)
                    shutil.copy2(staged_mp4.with_suffix(".json"), out_mp4.with_suffix(".json"))
                reused_staged = True
                manifest["used_prerender"] = True
                _write_manifest(manifest_path, manifest)
                print(f"[STEP A] Reusing verified pre-rendered bundle: {reason} (skipped render & Gemini)", flush=True)
            else:
                print(f"[STEP A WARN] Pre-rendered bundle failed ffprobe/zoom gate ({'; '.join(fails)}); rendering fresh.",
                      flush=True)
        else:
            print(f"[STEP A WARN] Pre-rendered bundle unusable ({reason}); rendering fresh.", flush=True)

    if not reused_staged:
        cli_args = [
            "--dry-run" if dry_run else "--stage-only",
            "--seed", str(seed),
            "--out", str(out_mp4),
        ]
        if brand_stills:
            cli_args.append("--brand-stills")
        if no_audio:
            cli_args.append("--no-audio")

        rc = ep_main.main(cli_args)
        if rc != 0:
            manifest["error"] = f"Step A render/gate exited with code {rc}"
            _write_manifest(manifest_path, manifest)
            return rc

    if dry_run:
        fails = validate.validate(str(out_mp4))
        if fails:
            manifest["stage"] = "step_a_validate"
            manifest["error"] = "; ".join(fails)
            _write_manifest(manifest_path, manifest)
            for f in fails:
                print(f"[DRY-RUN GATE FAIL] {f}", file=sys.stderr)
            return 3
        manifest["stage"] = "dry_run_complete"
        _write_manifest(manifest_path, manifest)
        return 0

    meta_path = out_mp4.with_suffix(".json")
    meta_json = json.loads(meta_path.read_text(encoding="utf-8"))

    if prerender_only:
        s_num, r_num, tag, digest = schedule.read_season_info(STATE_DIR)
        meta_json["prerender_meta"] = {
            "season": s_num,
            "race": r_num,
            "tag": tag,
            "state_hash": digest,
            "seed": seed,
            "rendered_utc": schedule.format_utc_rfc3339(dt.datetime.now(dt.timezone.utc)),
        }
        league.atomic_write_json(meta_path, meta_json)
        manifest.update(stage="prerender_complete", prerender_tag=tag)
        _write_manifest(manifest_path, manifest)
        print(f"[PRERENDER STEP A OK] {out_mp4} stamped for `{tag}` (state/ untouched)", flush=True)
        return 0

    pub_meta = meta_json["upload_metadata"]

    # Step B: Stage temporary MP4 asset -> create Instagram Reels container -> poll until FINISHED (no publish yet)
    tag = instagram.make_stage_tag()
    manifest.update(stage="step_b_ig_stage", ig_release_tag=tag)
    _write_manifest(manifest_path, manifest)
    tag, video_url = instagram.stage_ephemeral_release(out_mp4, tag=tag)

    manifest.update(stage="step_b_ig_container_poll")
    _write_manifest(manifest_path, manifest)
    creation_id = instagram.prepare_reel_container(video_url, pub_meta["ig_caption"])
    manifest.update(ig_creation_id=creation_id)
    _write_manifest(manifest_path, manifest)

    # Optional precision release gate: hold ready IG container until ~5s before target 6:30 PM IST
    if release_at_utc and str(release_at_utc).strip():
        clean_ts = schedule.validate_rfc3339(release_at_utc)
        target_dt = dt.datetime.fromisoformat(clean_ts.replace("Z", "+00:00"))
        fire_dt = target_dt - dt.timedelta(seconds=RELEASE_LEAD_BUFFER_S)
        rem_s = (fire_dt - dt.datetime.now(dt.timezone.utc)).total_seconds()
        if 0 < rem_s <= MAX_WORKER_RELEASE_WAIT_S:
            manifest.update(stage="step_b_wait_release", release_at_utc=clean_ts)
            _write_manifest(manifest_path, manifest)
            schedule.sleep_until(fire_dt, max_sleep_s=MAX_WORKER_RELEASE_WAIT_S, heartbeat_s=60.0, label="RELEASE GATE")
        elif rem_s > MAX_WORKER_RELEASE_WAIT_S:
            raise RuntimeError(f"release_at_utc is {rem_s:.0f}s away (exceeds worker gate {MAX_WORKER_RELEASE_WAIT_S:.0f}s)")

    # Step C: Upload YouTube Short -> immediately call IG media_publish
    manifest.update(stage="step_c_yt_upload")
    _write_manifest(manifest_path, manifest)
    yt_id = youtube.upload_short(
        out_mp4,
        pub_meta["title"],
        pub_meta["description"],
        pub_meta["tags"],
        privacy=privacy,
        category_id=pub_meta.get("category_id"),
    )
    manifest.update(yt_video_id=yt_id, stage="step_c_ig_media_publish")
    _write_manifest(manifest_path, manifest)
    print(f"[PUBLISHED YT SHORTS] https://youtube.com/shorts/{yt_id}", flush=True)

    ig_id = instagram.publish_prepared_reel(creation_id)
    manifest.update(ig_media_id=ig_id, both_published=True, stage="step_c_complete")
    _write_manifest(manifest_path, manifest)
    print(f"[PUBLISHED IG REELS] media_id={ig_id}", flush=True)
    return 0


def _commit_step_d(
    out_mp4: Path,
    manifest: dict[str, Any],
    state_dir: Path,
    commit_git: bool,
    today_utc: str,
    today_ist: str | None = None,
    prerender_tag: str | None = None,
    cleanup_prerender_fn: Callable[[str], bool] = prerender.delete_prerender_release,
) -> bool:
    """Step D: Delete temporary IG release, atomically advance & push `state/*.json`, clean pre-render release, remove local `.mp4`."""
    ig_tag = str(manifest.get("ig_release_tag") or "").strip()
    if ig_tag:
        instagram.cleanup_ephemeral_release_by_tag(ig_tag)

    meta_json = json.loads(out_mp4.with_suffix(".json").read_text(encoding="utf-8"))
    pending = meta_json["pending_state"]
    next_state = pending["next_state"]
    next_hof = pending["next_hof"]
    entry = dict(pending["history_entry"])
    entry.update(
        utc_date=today_utc,
        ist_date=today_ist or ist_today_str(),
        published_utc=schedule.format_utc_rfc3339(dt.datetime.now(dt.timezone.utc)),
        published=True,
        youtube_id=manifest.get("yt_video_id"),
        instagram_id=manifest.get("ig_media_id"),
    )

    hist_raw = league.load_json(state_dir / "episode_history.json", {"entries": []})
    entries = list(hist_raw.get("entries", []) if isinstance(hist_raw, dict) else hist_raw)
    entries.append(entry)
    league.save_all_state(next_state, next_hof, entries, state_dir=state_dir)

    pushed = True
    if commit_git:
        s_num = entry.get("season", 1)
        r_num = entry.get("race", 1)
        w_key = entry.get("winner", "hero")
        pushed = league.git_commit_state_safe(
            f"chore(league): S{s_num} R{r_num}/30 ({w_key} wins)",
            ROOT,
            dry_run=False,
        )
        print(f"[STEP D] git_commit_state_safe: {pushed}", flush=True)

    pre_tag = str(prerender_tag or "").strip()
    if pre_tag:
        try:
            cleaned = bool(cleanup_prerender_fn(pre_tag))
            print(f"[STEP D] deleted consumed pre-render release `{pre_tag}`: {cleaned}", flush=True)
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup after live publish
            print(f"[STEP D WARN] pre-render release cleanup error ({type(exc).__name__})", flush=True)

    _delete_local_media(out_mp4, preserve_dry_run=False)
    return pushed


def _read_upload_metadata(out_mp4: Path) -> dict[str, Any]:
    try:
        data = json.loads(out_mp4.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    meta = data.get("upload_metadata") if isinstance(data, dict) else None
    return dict(meta) if isinstance(meta, dict) else {}


def _run_engagement(
    engage_fn: Callable[[str | None, str | None, dict[str, Any]], dict[str, Any]] | None,
    manifest: dict[str, Any],
    upload_meta: dict[str, Any],
) -> dict[str, Any]:
    """v4.6 first comments on the live YT Short + IG Reel. Best-effort: errors are logged, never raised."""
    if engage_fn is None or not upload_meta:
        return {}
    try:
        res = engage_fn(manifest.get("yt_video_id"), manifest.get("ig_media_id"), upload_meta) or {}
    except Exception as exc:  # noqa: BLE001 - engagement must never fail an already-published episode
        res = {"engagement_error": alerts.redact(f"{type(exc).__name__}: {exc}")[:220]}
    for key, val in res.items():
        print(f"[ENGAGEMENT] {key}: {val}", flush=True)
    return res


def run_transactional_pipeline(
    dry_run: bool = False,
    force_run: bool = False,
    privacy: str = "public",
    brand_stills: bool = False,
    commit_git: bool = True,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    retry_wait_s: float = DEFAULT_RETRY_WAIT_S,
    max_attempts: int = MAX_ATTEMPTS,
    out_mp4: Path | None = None,
    state_dir: Path = STATE_DIR,
    worker_cmd_builder: Callable[[int, int, Path, Path], list[str]] | None = None,
    delete_yt_fn: Callable[[str], bool] = youtube.delete_video,
    cleanup_ig_fn: Callable[[str], bool] = instagram.cleanup_ephemeral_release_by_tag,
    alert_fn: Callable[[str, str], bool] = alerts.open_alert_issue,
    seed_override: int | None = None,
    engage_fn: Callable[[str | None, str | None, dict[str, Any]], dict[str, Any]] | None = engage.post_launch_engagement,
    prerender_only: bool = False,
    staged_mp4: Path | None = None,
    prerender_tag: str | None = None,
    target_ist: str | None = None,
    enforce_window: bool = False,
    early_window_min: int = schedule.DEFAULT_EARLY_WINDOW_MIN,
    late_window_min: int = schedule.DEFAULT_LATE_WINDOW_MIN,
    cleanup_prerender_fn: Callable[[str], bool] = prerender.delete_prerender_release,
    now_fn: Callable[[], dt.datetime] | None = None,
    sleep_fn: Callable[[float], Any] = time.sleep,
) -> int:
    get_now = now_fn or (lambda: dt.datetime.now(dt.timezone.utc))
    now_dt = get_now()
    today_utc = utc_today_str(now_dt)
    today_ist = ist_today_str(now_dt)

    if not dry_run and not prerender_only and not force_run and is_today_published(
        state_dir=state_dir, today_utc=today_utc, today_ist=today_ist,
    ):
        print(f"[DUPLICATE GUARD] Episode for UTC={today_utc} / IST={today_ist} is already published=true; exiting 0.",
              flush=True)
        return 0

    release_at_utc: str | None = None
    if not dry_run and not prerender_only and target_ist and str(target_ist).strip():
        status, target_dt_ist, delta_s = schedule.evaluate_publish_window(
            str(target_ist).strip(), early_window_min, late_window_min, now=now_dt,
        )
        if enforce_window and status in ("too_early", "too_late"):
            cur_ist_s = now_dt.astimezone(schedule.IST).strftime("%Y-%m-%d %H:%M IST")
            print(
                f"[WINDOW GUARD] {cur_ist_s} is `{status}` for {target_ist} IST "
                f"(delta={delta_s / 60:+.1f}m, allowed=[-{early_window_min}m, +{late_window_min}m]); skipping.",
                flush=True,
            )
            return 0
        if status == "wait":
            staged_ok = bool(staged_mp4 and prerender.verify_staged_bundle(staged_mp4, state_dir)[0])
            lead_s = 240 if staged_ok else 480
            wake_at = target_dt_ist.astimezone(dt.timezone.utc) - dt.timedelta(seconds=lead_s)
            schedule.sleep_until(
                wake_at,
                max_sleep_s=(max(0, int(early_window_min)) + 5) * 60,
                label="PUBLISH HOLD",
                sleep_fn=sleep_fn,
                now_fn=get_now,
            )
            release_at_utc = schedule.format_utc_rfc3339(target_dt_ist)
            # Refresh current dates after any hold across UTC midnight (never happens near 13:00 UTC, defensive)
            now_dt = get_now()
            today_utc = utc_today_str(now_dt)
            today_ist = ist_today_str(now_dt)

    default_name = "dry_run_s1_e1.mp4" if dry_run else "episode.mp4"
    target_mp4 = (out_mp4 or (OUTPUT_DIR / default_name)).resolve()
    target_mp4.parent.mkdir(parents=True, exist_ok=True)

    rng = random.SystemRandom()
    failure_notes: list[str] = []

    for attempt in range(1, max_attempts + 1):
        snap = snapshot_state(state_dir=state_dir)
        seed = (seed_override if (attempt == 1 and seed_override is not None) else rng.randint(10000, 99999))
        fd, mf_str = tempfile.mkstemp(prefix=f"ttc_attempt{attempt}_", suffix=".json")
        os.close(fd)
        manifest_path = Path(mf_str)

        if worker_cmd_builder is not None:
            cmd = worker_cmd_builder(attempt, seed, target_mp4, manifest_path)
        else:
            cmd = [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker",
                "--seed", str(seed),
                "--out", str(target_mp4),
                "--manifest", str(manifest_path),
                "--privacy", privacy,
            ]
            if dry_run:
                cmd.append("--dry-run")
            if prerender_only:
                cmd.append("--prerender-only")
            if brand_stills:
                cmd.append("--brand-stills")
            # Reuse pre-rendered video on Attempt 1; Attempt 2 renders fresh for true auto-recreate recovery.
            if attempt == 1 and staged_mp4 is not None and not dry_run and not prerender_only:
                cmd.extend(["--from-staged", str(staged_mp4.resolve())])
            if release_at_utc and not dry_run and not prerender_only:
                cmd.extend(["--release-at-utc", release_at_utc])

        mode_label = "prerender" if prerender_only else ("dry_run" if dry_run else "live")
        print(f"\n=== [ATTEMPT {attempt}/{max_attempts}] seed={seed} timeout={timeout_s:.0f}s mode={mode_label} ===",
              flush=True)
        t0 = time.monotonic()
        proc: subprocess.Popen[Any] | None = None
        timed_out = False
        rc = 1

        try:
            proc = subprocess.Popen(cmd, cwd=str(ROOT), start_new_session=True)
            proc.wait(timeout=timeout_s)
            rc = int(proc.returncode or 0)
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = 124
        except Exception as exc:  # noqa: BLE001
            rc = 125
            print(f"[SUPERVISOR ERROR] {type(exc).__name__}: {alerts.redact(str(exc))}", flush=True)

        elapsed = time.monotonic() - t0
        manifest = _read_manifest(manifest_path)

        if not timed_out and rc == 0:
            if manifest_path.exists():
                manifest_path.unlink()
            if dry_run:
                _delete_local_media(target_mp4, preserve_dry_run=True)
                restore_state_snapshot(snap, state_dir=state_dir)
                print(f"[DRY-RUN SUCCESS] {target_mp4} verified in {elapsed:.1f}s (state/ untouched)", flush=True)
                return 0
            if prerender_only:
                _delete_local_media(target_mp4, preserve_dry_run=True)
                restore_state_snapshot(snap, state_dir=state_dir)
                print(f"[PRERENDER SUCCESS] {target_mp4} staged in {elapsed:.1f}s (state/ untouched)", flush=True)
                return 0
            upload_meta = _read_upload_metadata(target_mp4)   # read before Step D deletes local files
            ok_commit = _commit_step_d(
                target_mp4,
                manifest,
                state_dir=state_dir,
                commit_git=commit_git,
                today_utc=today_utc,
                today_ist=today_ist,
                prerender_tag=prerender_tag,
                cleanup_prerender_fn=cleanup_prerender_fn,
            )
            if ok_commit:
                print(f"[LIVE PUBLISH SUCCESS] Attempt {attempt} completed in {elapsed:.1f}s", flush=True)
            _run_engagement(engage_fn, manifest, upload_meta)   # videos are live either way; never fatal
            if ok_commit:
                return 0
            reason = f"Attempt {attempt} failed at step_d_git_push after {elapsed:.1f}s"
            failure_notes.append(reason)
            print(f"[STEP D GIT WARN] {reason}", file=sys.stderr, flush=True)
            alert_fn(
                "[ToonToonCastle Alert] Step D State Git Push Failed",
                f"Video published on YT+IG, but pushing `state/*.json` failed:\n\n- {reason}",
            )
            return 5

        rb = rollback_attempt(
            proc,
            manifest_path,
            target_mp4,
            snap,
            state_dir=state_dir,
            delete_yt_fn=delete_yt_fn,
            cleanup_ig_fn=cleanup_ig_fn,
        )
        cause = f"TIMEOUT > {timeout_s:.0f}s" if timed_out else f"exit={rc} ({manifest.get('error', 'fatal error')})"
        note = f"Attempt {attempt}/{max_attempts} failed at `{rb['stage']}` after {elapsed:.1f}s — {alerts.redact(cause)}"
        failure_notes.append(note)
        print(f"[ATTEMPT {attempt} ROLLED BACK] {note}", file=sys.stderr, flush=True)

        if attempt < max_attempts:
            print(f"[AUTO-RECREATE] Waiting {retry_wait_s:.1f}s before launching Attempt {attempt + 1} with fresh seed...",
                  flush=True)
            sleep_fn(retry_wait_s)

    summary_msg = "\n".join(f"- {n}" for n in failure_notes)
    if not dry_run:
        title_kind = "Daily Pre-Render" if prerender_only else "Daily Episode"
        alert_fn(
            f"[ToonToonCastle Alert] {title_kind} Failed After {max_attempts} Attempts ({today_ist})",
            f"All {max_attempts} transactional attempts timed out or failed (`state/*.json` rolled back cleanly; "
            f"zero duplicate videos left behind):\n\n{summary_msg}",
        )
    return 1


def cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ToonToonCastle v4.5 Transactional 10-Min Watchdog Runner")
    ap.add_argument("--dry-run", action="store_true", help="run Step A + gates only; keep preview MP4, leave state/ untouched")
    ap.add_argument("--prerender-only", action="store_true",
                    help="run Step A + gates + stamp prerender_meta without publishing or touching state/")
    ap.add_argument("--from-staged", default=None,
                    help="path to pre-rendered episode.mp4 (+ sibling .json); skips Step A if valid and matches state/")
    ap.add_argument("--prerender-tag", default=None,
                    help="optional GitHub pre-release tag (prerender-sS-rR) to delete after Step D succeeds")
    ap.add_argument("--target-ist", default=None,
                    help="optional HH:MM IST target publish time (e.g. 18:30); holds ready upload until target")
    ap.add_argument("--enforce-window", action="store_true",
                    help="skip exit 0 if outside [target - early_window_min, target + late_window_min] IST")
    ap.add_argument("--early-window-min", type=int, default=schedule.DEFAULT_EARLY_WINDOW_MIN)
    ap.add_argument("--late-window-min", type=int, default=schedule.DEFAULT_LATE_WINDOW_MIN)
    ap.add_argument("--force-run", action="store_true", help="bypass Same-Day Duplicate Guard")
    ap.add_argument("--brand-stills", action="store_true",
                    help="export verify_gameplay_brand.png (t=5.0s) and verify_winner_brand.png")
    ap.add_argument("--privacy", choices=["public", "unlisted", "private"], default="public")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    ap.add_argument("--no-git-push", action="store_true", help="update state/*.json locally without git commit/push")
    # Internal worker flags
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--manifest", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--no-audio", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--release-at-utc", default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    if a.worker:
        if not a.out or not a.manifest or a.seed is None:
            raise SystemExit("worker requires --seed, --out, and --manifest")
        try:
            return _worker_execute(
                seed=int(a.seed),
                out_mp4=Path(a.out).resolve(),
                manifest_path=Path(a.manifest).resolve(),
                dry_run=bool(a.dry_run),
                privacy=a.privacy,
                brand_stills=bool(a.brand_stills),
                no_audio=bool(a.no_audio),
                prerender_only=bool(a.prerender_only),
                staged_mp4=(Path(a.from_staged).resolve() if a.from_staged else None),
                release_at_utc=a.release_at_utc,
            )
        except Exception as exc:  # noqa: BLE001
            mf = Path(a.manifest).resolve()
            cur = _read_manifest(mf)
            cur["error"] = alerts.redact(f"{type(exc).__name__}: {exc}")
            _write_manifest(mf, cur)
            print(f"[WORKER ERROR] {cur['error']}", file=sys.stderr, flush=True)
            return 1

    out_path = Path(a.out).resolve() if a.out else None
    staged_path = Path(a.from_staged).resolve() if a.from_staged else None
    return run_transactional_pipeline(
        dry_run=bool(a.dry_run),
        force_run=bool(a.force_run),
        privacy=a.privacy,
        brand_stills=bool(a.brand_stills),
        commit_git=not a.no_git_push,
        timeout_s=float(a.timeout),
        out_mp4=out_path,
        seed_override=a.seed,
        prerender_only=bool(a.prerender_only),
        staged_mp4=staged_path,
        prerender_tag=a.prerender_tag,
        target_ist=a.target_ist,
        enforce_window=bool(a.enforce_window),
        early_window_min=int(a.early_window_min),
        late_window_min=int(a.late_window_min),
    )


if __name__ == "__main__":
    sys.exit(cli())
