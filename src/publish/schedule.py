"""IST publishing schedule, window gating, and RFC3339 helpers (stdlib-only).

Used by:
- `.github/workflows/daily_episode.yml` & `.github/workflows/prerender_daily.yml` fast pre-checks (no pip install).
- `run_daily_episode.py` for strict 6:30 PM IST (`13:00 UTC`) window enforcement and exact-minute release gating.
- `src/recap/run.py` & `src/publish/youtube.py` for native YouTube `publishAt` scheduling.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEFAULT_PUBLISH_IST = "18:30"       # 6:30 PM IST == 13:00 UTC
DEFAULT_EARLY_WINDOW_MIN = 255      # 4h 15m before 18:30 IST (14:15 IST / 08:45 UTC)
DEFAULT_LATE_WINDOW_MIN = 60        # 60m after 18:30 IST (19:30 IST / 14:00 UTC)
YT_MIN_SCHEDULE_LEAD_S = 900        # 15m buffer for native YouTube `publishAt`
_SAFE_HHMM = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_SAFE_RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$")


def parse_hhmm(value: str) -> tuple[int, int]:
    """Parses strict `HH:MM` (24-hour clock) and returns `(hour, minute)`."""
    raw = str(value or "").strip()
    m = _SAFE_HHMM.match(raw)
    if not m:
        raise ValueError(f"invalid HH:MM time: {raw!r}")
    return int(m.group(1)), int(m.group(2))


def validate_rfc3339(value: str) -> str:
    """Validates a strict RFC3339 timestamp with timezone offset (or `Z`) and returns it stripped."""
    raw = str(value or "").strip()
    if not _SAFE_RFC3339.match(raw):
        raise ValueError("publish_at must be an RFC3339 timestamp like YYYY-MM-DDTHH:MM:SSZ")
    dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return raw


def format_utc_rfc3339(ts: dt.datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_today_str(now: dt.datetime | None = None) -> str:
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    return cur.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")


def ist_today_str(now: dt.datetime | None = None) -> str:
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    return cur.astimezone(IST).strftime("%Y-%m-%d")


def target_datetime_ist(hhmm: str = DEFAULT_PUBLISH_IST, now: dt.datetime | None = None) -> dt.datetime:
    """Returns today's target `hhmm` datetime in IST (`UTC+05:30`)."""
    hour, minute = parse_hhmm(hhmm)
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    cur_ist = cur.astimezone(IST)
    return cur_ist.replace(hour=hour, minute=minute, second=0, microsecond=0)


def evaluate_publish_window(
    hhmm: str = DEFAULT_PUBLISH_IST,
    early_min: int = DEFAULT_EARLY_WINDOW_MIN,
    late_min: int = DEFAULT_LATE_WINDOW_MIN,
    now: dt.datetime | None = None,
) -> tuple[str, dt.datetime, float]:
    """Evaluates whether `now` is inside the allowed IST daily publish window.

    Returns `(status, target_ist, delta_s)` where `delta_s = (target_ist - now_ist).total_seconds()`:
    - `"too_early"`: more than `early_min` minutes before target (skip; wait for a closer cron).
    - `"wait"`: within `(0, early_min]` minutes before target (hold until target).
    - `"now"`: within `[0, late_min]` minutes after target (publish immediately).
    - `"too_late"`: more than `late_min` minutes past target (skip; never publish at 2 AM IST).
    """
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    cur_ist = cur.astimezone(IST)
    target_ist = target_datetime_ist(hhmm, now=cur_ist)
    delta_s = (target_ist - cur_ist).total_seconds()
    if delta_s > max(0, int(early_min)) * 60:
        return "too_early", target_ist, delta_s
    if delta_s > 0:
        return "wait", target_ist, delta_s
    if delta_s >= -max(0, int(late_min)) * 60:
        return "now", target_ist, delta_s
    return "too_late", target_ist, delta_s


def next_youtube_publish_at(
    hhmm: str = DEFAULT_PUBLISH_IST,
    min_lead_s: int = YT_MIN_SCHEDULE_LEAD_S,
    late_min: int = DEFAULT_LATE_WINDOW_MIN,
    now: dt.datetime | None = None,
) -> str | None:
    """Computes the RFC3339 UTC timestamp for YouTube native `publishAt` targeting `hhmm` IST.

    - If today's target is at least `min_lead_s` in the future -> schedules today at `hhmm` IST.
    - If `now` is within `[target - min_lead_s, target + late_min]` -> returns `None` (publish live now).
    - If `now` is more than `late_min` past today's target -> schedules tomorrow at `hhmm` IST.
    """
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    cur_ist = cur.astimezone(IST)
    today_target = target_datetime_ist(hhmm, now=cur_ist)
    delta_s = (today_target - cur_ist).total_seconds()
    if delta_s >= max(0, int(min_lead_s)):
        return format_utc_rfc3339(today_target)
    if delta_s >= -max(0, int(late_min)) * 60:
        return None
    return format_utc_rfc3339(today_target + dt.timedelta(days=1))


def sleep_until(
    target: dt.datetime,
    max_sleep_s: float | None = None,
    heartbeat_s: float = 900.0,
    label: str = "SCHEDULE",
    log: Callable[[str], Any] = print,
    sleep_fn: Callable[[float], Any] = time.sleep,
    now_fn: Callable[[], dt.datetime] | None = None,
) -> float:
    """Sleeps in bounded chunks until `target` (UTC/aware datetime). Returns total seconds slept."""
    if target.tzinfo is None:
        target = target.replace(tzinfo=dt.timezone.utc)
    get_now = now_fn or (lambda: dt.datetime.now(dt.timezone.utc))
    remaining = (target - get_now()).total_seconds()
    if remaining <= 0:
        return 0.0
    if max_sleep_s is not None and remaining > max_sleep_s:
        raise ValueError(f"wait {remaining:.0f}s exceeds max_sleep_s {max_sleep_s:.0f}s")
    slept = 0.0
    step_cap = max(1.0, float(heartbeat_s))
    target_ist = target.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    target_utc = format_utc_rfc3339(target)
    while remaining > 0:
        chunk = min(remaining, step_cap)
        mins, secs = divmod(int(remaining), 60)
        log(f"[{label}] Holding {mins}m {secs:02d}s until {target_ist} ({target_utc})...")
        sleep_fn(chunk)
        slept += chunk
        remaining = (target - get_now()).total_seconds()
    return slept


def read_season_info(state_dir: Path) -> tuple[int, int, str, str]:
    """Reads `(season, race, prerender_tag, state_hash)` from `state/season_state.json` (stdlib-only)."""
    st_path = state_dir / "season_state.json"
    raw = json.loads(st_path.read_text(encoding="utf-8"))
    season = int(raw.get("season_number") or 1)
    race = int(raw.get("race_number") or 1)
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    tag = f"prerender-s{season}-r{race}"
    return season, race, tag, digest


def is_day_published(state_dir: Path, today_utc: str, today_ist: str | None = None) -> bool:
    """Stdlib duplicate guard: True if `episode_history.json` has `published: true` for today's UTC or IST date."""
    hist_path = state_dir / "episode_history.json"
    if not hist_path.is_file():
        return False
    try:
        raw = json.loads(hist_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    entries = raw.get("entries", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    for e in entries:
        if not isinstance(e, dict) or e.get("published") is not True:
            continue
        if e.get("utc_date") == today_utc:
            return True
        if today_ist and e.get("ist_date") == today_ist:
            return True
    return False


def _emit_github_outputs(kv: dict[str, str]) -> None:
    for k, v in kv.items():
        print(f"{k}={v}", flush=True)
    gh_out = (os.environ.get("GITHUB_OUTPUT") or "").strip()
    if gh_out:
        with Path(gh_out).open("a", encoding="utf-8") as fh:
            for k, v in kv.items():
                fh.write(f"{k}={v}\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ToonToonCastle IST schedule fast pre-check CLI (stdlib-only)")
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--target-ist", default=DEFAULT_PUBLISH_IST)
    ap.add_argument("--early-window-min", type=int, default=DEFAULT_EARLY_WINDOW_MIN)
    ap.add_argument("--late-window-min", type=int, default=DEFAULT_LATE_WINDOW_MIN)
    ap.add_argument("--check-daily", action="store_true", help="evaluate duplicate guard + IST window for daily publish")
    ap.add_argument("--bypass-window", action="store_true", help="skip early/late IST window check (manual runs)")
    ap.add_argument("--force-run", action="store_true", help="bypass same-day duplicate guard")
    ap.add_argument("--wait-for-daily", action="store_true", help="sleep until target_ist - lead_seconds")
    ap.add_argument("--lead-seconds", type=int, default=360, help="wake this many seconds before target_ist")
    ap.add_argument("--season-info", action="store_true", help="print season/race/prerender_tag/state_hash")
    a = ap.parse_args(argv)

    state_dir = Path(a.state_dir)
    if a.season_info:
        season, race, tag, digest = read_season_info(state_dir)
        _emit_github_outputs({
            "season": str(season),
            "race": str(race),
            "prerender_tag": tag,
            "state_hash": digest,
        })
        return 0

    now = dt.datetime.now(dt.timezone.utc)
    if a.check_daily:
        season, race, tag, digest = read_season_info(state_dir)
        t_utc = utc_today_str(now)
        t_ist = ist_today_str(now)
        status, target_ist, delta_s = evaluate_publish_window(
            a.target_ist, a.early_window_min, a.late_window_min, now=now,
        )
        should_run = True
        reason = f"window_{status}"
        if not a.force_run and is_day_published(state_dir, t_utc, t_ist):
            should_run = False
            reason = "already_published_today"
        elif not a.bypass_window and status in ("too_early", "too_late"):
            should_run = False
            reason = f"outside_ist_window_{status}"
        _emit_github_outputs({
            "should_run": "true" if should_run else "false",
            "reason": reason,
            "window_status": status,
            "now_ist": now.astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            "target_ist": target_ist.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            "target_utc": format_utc_rfc3339(target_ist),
            "delta_s": str(int(round(delta_s))),
            "season": str(season),
            "race": str(race),
            "prerender_tag": tag,
            "state_hash": digest,
        })
        return 0

    if a.wait_for_daily:
        status, target_ist, delta_s = evaluate_publish_window(
            a.target_ist, a.early_window_min, a.late_window_min, now=now,
        )
        if status == "too_early":
            print(f"[SCHEDULE] Too early ({delta_s / 60:.1f}m before {a.target_ist} IST); refusing long wait.", flush=True)
            return 2
        if status == "too_late":
            print(f"[SCHEDULE] Too late ({-delta_s / 60:.1f}m past {a.target_ist} IST); skipping.", flush=True)
            return 0
        wake_at = target_ist.astimezone(dt.timezone.utc) - dt.timedelta(seconds=max(0, int(a.lead_seconds)))
        max_wait = (max(0, int(a.early_window_min)) + 5) * 60
        sleep_until(wake_at, max_sleep_s=max_wait, label="DAILY HOLD")
        return 0

    ap.print_help()
    return 0


__all__ = [
    "DEFAULT_EARLY_WINDOW_MIN",
    "DEFAULT_LATE_WINDOW_MIN",
    "DEFAULT_PUBLISH_IST",
    "IST",
    "YT_MIN_SCHEDULE_LEAD_S",
    "evaluate_publish_window",
    "format_utc_rfc3339",
    "is_day_published",
    "ist_today_str",
    "next_youtube_publish_at",
    "parse_hhmm",
    "read_season_info",
    "sleep_until",
    "target_datetime_ist",
    "utc_today_str",
    "validate_rfc3339",
]


if __name__ == "__main__":
    sys.exit(main())
