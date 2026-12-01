"""Unit tests for off-peak pre-render staging, strict 6:30 PM IST window gating, and YouTube publishAt."""
from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.publish import prerender, schedule, youtube

ROOT = Path(__file__).resolve().parent.parent
IST = schedule.IST


class TestISTScheduleHelpers(unittest.TestCase):
    def test_parse_hhmm_and_validate_rfc3339(self) -> None:
        self.assertEqual(schedule.parse_hhmm("18:30"), (18, 30))
        self.assertEqual(schedule.parse_hhmm("00:05"), (0, 5))
        for bad in ("", "24:00", "18:60", "6:30", "18:30;rm"):
            with self.assertRaises(ValueError):
                schedule.parse_hhmm(bad)

        self.assertEqual(schedule.validate_rfc3339("2026-12-02T13:00:00Z"), "2026-12-02T13:00:00Z")
        self.assertEqual(schedule.validate_rfc3339("2026-12-02T18:30:00+05:30"), "2026-12-02T18:30:00+05:30")
        for bad in ("", "2026-12-02", "2026-12-02 13:00:00Z", "2026-13-99T00:00:00Z", "bad"):
            with self.assertRaises(ValueError):
                schedule.validate_rfc3339(bad)

    def test_evaluate_publish_window_strict_630pm_ist(self) -> None:
        # 02:00 AM IST (20:30 UTC previous day) -> MUST be too_early (never dump at 2 AM IST!)
        t_2am = dt.datetime(2026, 12, 2, 2, 0, tzinfo=IST)
        st, target, delta = schedule.evaluate_publish_window("18:30", 255, 60, now=t_2am)
        self.assertEqual(st, "too_early")
        self.assertEqual(schedule.format_utc_rfc3339(target), "2026-12-02T13:00:00Z")
        self.assertGreater(delta, 16 * 3600)

        # 14:15 IST (08:45 UTC, 255m early) -> wait
        t_early_edge = dt.datetime(2026, 12, 2, 14, 15, tzinfo=IST)
        st, _, delta = schedule.evaluate_publish_window("18:30", 255, 60, now=t_early_edge)
        self.assertEqual(st, "wait")
        self.assertEqual(int(delta), 255 * 60)

        # 18:30 IST (13:00 UTC) and 19:15 IST -> now
        for hm in ((18, 30), (19, 15), (19, 30)):
            st, _, _ = schedule.evaluate_publish_window("18:30", 255, 60, now=dt.datetime(2026, 12, 2, *hm, tzinfo=IST))
            self.assertEqual(st, "now", hm)

        # 19:31 IST and 23:45 IST -> too_late
        for hm in ((19, 31), (23, 45)):
            st, _, _ = schedule.evaluate_publish_window("18:30", 255, 60, now=dt.datetime(2026, 12, 2, *hm, tzinfo=IST))
            self.assertEqual(st, "too_late", hm)

    def test_next_youtube_publish_at(self) -> None:
        # 2:00 AM IST on Dec 2 -> same-day Dec 2 18:30 IST (13:00Z)
        self.assertEqual(
            schedule.next_youtube_publish_at("18:30", now=dt.datetime(2026, 12, 2, 2, 0, tzinfo=IST)),
            "2026-12-02T13:00:00Z",
        )
        # 18:20 IST -> within 15m lead -> immediate (None)
        self.assertIsNone(schedule.next_youtube_publish_at("18:30", now=dt.datetime(2026, 12, 2, 18, 20, tzinfo=IST)))
        # 19:15 IST -> within 60m late catch-up -> immediate (None)
        self.assertIsNone(schedule.next_youtube_publish_at("18:30", now=dt.datetime(2026, 12, 2, 19, 15, tzinfo=IST)))
        # 21:00 IST on Dec 1 -> next day Dec 2 18:30 IST (13:00Z)
        self.assertEqual(
            schedule.next_youtube_publish_at("18:30", now=dt.datetime(2026, 12, 1, 21, 0, tzinfo=IST)),
            "2026-12-02T13:00:00Z",
        )

    def test_sleep_until_chunks_and_cap(self) -> None:
        clock = [dt.datetime(2026, 12, 2, 12, 30, 0, tzinfo=dt.timezone.utc)]
        target = dt.datetime(2026, 12, 2, 13, 0, 0, tzinfo=dt.timezone.utc)
        chunks: list[float] = []

        def fake_sleep(sec: float) -> None:
            chunks.append(sec)
            clock[0] = clock[0] + dt.timedelta(seconds=sec)

        slept = schedule.sleep_until(target, max_sleep_s=3600, heartbeat_s=900, log=lambda *_: None,
                                     sleep_fn=fake_sleep, now_fn=lambda: clock[0])
        self.assertEqual(slept, 1800.0)
        self.assertEqual(chunks, [900.0, 900.0])

        with self.assertRaises(ValueError):
            schedule.sleep_until(
                dt.datetime(2026, 12, 2, 18, 0, 0, tzinfo=dt.timezone.utc),
                max_sleep_s=60,
                log=lambda *_: None,
                sleep_fn=fake_sleep,
                now_fn=lambda: dt.datetime(2026, 12, 2, 12, 0, 0, tzinfo=dt.timezone.utc),
            )

    def test_is_day_published_supports_ist_and_legacy_utc_date(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="ttc_sched_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "episode_history.json").write_text(json.dumps({
            "entries": [
                {"season": 1, "race": 1, "utc_date": "2026-12-01", "published": True},
                {"season": 1, "race": 2, "utc_date": "2026-12-01", "ist_date": "2026-12-02", "published": True},
                {"season": 1, "race": 3, "utc_date": "2026-12-03", "ist_date": "2026-12-03", "published": False},
            ]
        }), encoding="utf-8")
        self.assertTrue(schedule.is_day_published(tmp, "2026-12-01", None))
        self.assertTrue(schedule.is_day_published(tmp, "2026-12-02", "2026-12-02"))
        self.assertFalse(schedule.is_day_published(tmp, "2026-12-03", "2026-12-03"))


class TestYouTubePublishAt(unittest.TestCase):
    def test_upload_short_sets_private_and_publish_at(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="ttc_yt_sched_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        mp4 = tmp / "ep.mp4"
        mp4.write_bytes(b"0" * 64)

        req = mock.Mock()
        req.post.return_value = mock.Mock(status_code=200, headers={"Location": "https://upload.example/resumable"})
        req.put.return_value = mock.Mock(status_code=200, json=lambda: {"id": "AbCdEf12345"})

        with mock.patch.object(youtube, "access_token", return_value=("tok", 3600, "youtube")), \
                mock.patch.object(youtube, "_requests", return_value=req), \
                mock.patch.dict("os.environ", {"YOUTUBE_EXPECTED_CHANNEL_ID": ""}):
            vid = youtube.upload_short(
                mp4, "Title", "Desc", ["tag"], privacy="public", category_id="20",
                publish_at="2026-12-02T13:00:00Z",
            )
        self.assertEqual(vid, "AbCdEf12345")
        status = req.post.call_args.kwargs["json"]["status"]
        self.assertEqual(status["privacyStatus"], "private")
        self.assertEqual(status["publishAt"], "2026-12-02T13:00:00Z")
        self.assertFalse(status["selfDeclaredMadeForKids"])

        with self.assertRaises(ValueError):
            youtube.upload_short(mp4, "T", "D", [], privacy="unlisted", publish_at="2026-12-02T13:00:00Z")
        with self.assertRaises(ValueError):
            youtube.upload_short(mp4, "T", "D", [], privacy="public", publish_at="not-a-timestamp")


class TestPrerenderStaging(unittest.TestCase):
    def test_tag_validation_and_bundle_verification(self) -> None:
        self.assertEqual(prerender.prerender_tag(1, 11), "prerender-s1-r11")
        for bad in ("", "ig-stage-1-2", "prerender-s1-r11;id", "../prerender-s1-r1"):
            with self.assertRaises(ValueError):
                prerender.validate_tag(bad)

        tmp = Path(tempfile.mkdtemp(prefix="ttc_pre_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        st_dir = tmp / "state"
        st_dir.mkdir()
        st_payload = {"season_number": 1, "race_number": 11, "total_day": 11, "stats": {}}
        (st_dir / "season_state.json").write_text(json.dumps(st_payload), encoding="utf-8")
        _, _, tag, digest = schedule.read_season_info(st_dir)
        self.assertEqual(tag, "prerender-s1-r11")

        mp4 = tmp / "episode.mp4"
        mp4.write_bytes(b"MP4DATA")
        meta_doc = {
            "season": 1,
            "race": 11,
            "prerender_meta": {"season": 1, "race": 11, "tag": tag, "state_hash": digest},
            "upload_metadata": {"title": "T", "description": "D", "tags": ["a"], "ig_caption": "C"},
            "pending_state": {
                "next_state": {"season_number": 1, "race_number": 12},
                "next_hof": {"seasons": []},
                "history_entry": {"season": 1, "race": 11, "winner": "bonk"},
            },
        }
        mp4.with_suffix(".json").write_text(json.dumps(meta_doc), encoding="utf-8")
        ok, _, _ = prerender.verify_staged_bundle(mp4, st_dir)
        self.assertTrue(ok)

        # Mutate season_state.json -> hash mismatch must invalidate stale pre-render!
        st_payload["stats"] = {"bonk": {"points": 99}}
        (st_dir / "season_state.json").write_text(json.dumps(st_payload), encoding="utf-8")
        ok2, reason2, _ = prerender.verify_staged_bundle(mp4, st_dir)
        self.assertFalse(ok2)
        self.assertIn("hash mismatch", reason2)


class TestCopyAndRecapWorkflow(unittest.TestCase):
    def test_schedule_copy_uses_630pm_ist(self) -> None:
        meta_src = (ROOT / "src" / "publish" / "metadata.py").read_text(encoding="utf-8")
        self.assertIn("6:30 PM IST", meta_src)
        self.assertNotIn("8 PM IST", meta_src)

        recap_run_src = (ROOT / "src" / "recap" / "run.py").read_text(encoding="utf-8")
        self.assertIn("6:30 PM IST", recap_run_src)
        self.assertNotIn("8 PM IST", recap_run_src)

        recap_vid_src = (ROOT / "src" / "recap" / "video.py").read_text(encoding="utf-8")
        self.assertIn("6:30 PM IST", recap_vid_src)
        self.assertNotIn("8 PM IST", recap_vid_src)

    def test_recap_workflow_timeout_and_schedule(self) -> None:
        recap_wf = (ROOT / ".github" / "workflows" / "recap.yml").read_text(encoding="utf-8")
        self.assertIn("timeout-minutes: 45", recap_wf)
        self.assertIn('--target-ist "18:30"', recap_wf)
        self.assertNotIn("python -m src.recap.run $ARGS", recap_wf)


class TestSupervisorWindowAndPrerender(unittest.TestCase):
    def test_enforce_window_skips_at_2am_ist_without_running_worker(self) -> None:
        try:
            import run_daily_episode as rde
        except ModuleNotFoundError as exc:
            self.skipTest(f"optional runtime dependency unavailable locally: {exc}")

        tmp = Path(tempfile.mkdtemp(prefix="ttc_sup_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        st_dir = tmp / "state"
        shutil.copytree(ROOT / "state", st_dir)
        calls: list[int] = []
        rc = rde.run_transactional_pipeline(
            force_run=True,
            commit_git=False,
            out_mp4=tmp / "out" / "episode.mp4",
            state_dir=st_dir,
            target_ist="18:30",
            enforce_window=True,
            now_fn=lambda: dt.datetime(2026, 12, 2, 2, 0, tzinfo=IST),
            worker_cmd_builder=lambda att, *_a: (calls.append(att), ["false"])[1],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])

    def test_prerender_only_preserves_mp4_and_leaves_state_untouched(self) -> None:
        try:
            import run_daily_episode as rde
        except ModuleNotFoundError as exc:
            self.skipTest(f"optional runtime dependency unavailable locally: {exc}")

        tmp = Path(tempfile.mkdtemp(prefix="ttc_sup_pre_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        st_dir = tmp / "state"
        shutil.copytree(ROOT / "state", st_dir)
        orig_season = (st_dir / "season_state.json").read_bytes()
        out_mp4 = tmp / "prerender" / "episode.mp4"
        import sys as _sys

        rc = rde.run_transactional_pipeline(
            prerender_only=True,
            commit_git=False,
            out_mp4=out_mp4,
            state_dir=st_dir,
            worker_cmd_builder=lambda _att, _seed, mp4, mf: [
                _sys.executable, "-c",
                f"import json, pathlib; "
                f"pathlib.Path({str(mp4)!r}).write_bytes(b'PRE_MP4'); "
                f"pathlib.Path({str(mp4.with_suffix('.json'))!r}).write_text(json.dumps({{'ok': True}})); "
                f"pathlib.Path({str(mf)!r}).write_text(json.dumps({{'stage': 'prerender_complete'}}))",
            ],
        )
        self.assertEqual(rc, 0)
        self.assertTrue(out_mp4.is_file())
        self.assertTrue(out_mp4.with_suffix(".json").is_file())
        self.assertEqual((st_dir / "season_state.json").read_bytes(), orig_season)


if __name__ == "__main__":
    unittest.main()
