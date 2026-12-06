#!/usr/bin/env python3
"""Unit tests for recorder.py.

Subprocess calls (arecord, ffmpeg, nmcli, the network scripts) are mocked
throughout - these tests exercise our own logic (state handling, path safety,
caching decisions), not the external tools themselves. The one exception is
stop(), which uses a real short-lived `sleep` child process so the actual
SIGINT/zombie-reaping behavior (the source of a real bug we hit in
production) is genuinely exercised rather than assumed.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import recorder  # noqa: E402


class RecorderTestCase(unittest.TestCase):
    """Redirects RECORDINGS_DIR/STATE_FILE to a throwaway temp dir per test."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self._orig_recordings_dir = recorder.RECORDINGS_DIR
        self._orig_state_file = recorder.STATE_FILE
        self._orig_channel_map_file = recorder.CHANNEL_MAP_FILE
        self._orig_channel_map_presets_file = recorder.CHANNEL_MAP_PRESETS_FILE
        recorder.RECORDINGS_DIR = self.tmp_path
        recorder.STATE_FILE = self.tmp_path / ".recorder_state.json"
        recorder.CHANNEL_MAP_FILE = self.tmp_path / ".channel_map.json"
        recorder.CHANNEL_MAP_PRESETS_FILE = self.tmp_path / ".channel_map_presets.json"

    def tearDown(self):
        recorder.RECORDINGS_DIR = self._orig_recordings_dir
        recorder.STATE_FILE = self._orig_state_file
        recorder.CHANNEL_MAP_FILE = self._orig_channel_map_file
        recorder.CHANNEL_MAP_PRESETS_FILE = self._orig_channel_map_presets_file
        self._tmpdir.cleanup()

    def _touch(self, name, mtime_offset=0):
        recorder.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        p = recorder.RECORDINGS_DIR / name
        p.write_bytes(b"dummy")
        if mtime_offset:
            t = time.time() + mtime_offset
            os.utime(p, (t, t))
        return p


class FindCardIndexTests(RecorderTestCase):
    @patch("recorder.subprocess.run")
    def test_finds_matching_card(self, mock_run):
        mock_run.return_value = MagicMock(stdout=(
            "**** List of CAPTURE Hardware Devices ****\n"
            "card 0: Headphones [bcm2835 Headphones], device 0: ...\n"
            "card 1: XR18 [XR18], device 0: USB Audio [USB Audio]\n"
        ))
        self.assertEqual(recorder.find_card_index("XR18"), 1)

    @patch("recorder.subprocess.run")
    def test_raises_when_not_found(self, mock_run):
        mock_run.return_value = MagicMock(stdout="**** List of CAPTURE Hardware Devices ****\n")
        with self.assertRaises(recorder.RecorderError):
            recorder.find_card_index("XR18")

    @patch("recorder.subprocess.run", side_effect=FileNotFoundError())
    def test_raises_when_arecord_missing(self, mock_run):
        with self.assertRaises(recorder.RecorderError):
            recorder.find_card_index("XR18")


class SanitizeRecordingNameTests(unittest.TestCase):
    def test_keeps_safe_characters(self):
        self.assertEqual(recorder._sanitize_recording_name("Soundcheck_1"), "Soundcheck_1")

    def test_collapses_whitespace_and_punctuation_to_hyphens(self):
        self.assertEqual(recorder._sanitize_recording_name("Main Set!! (acoustic)"), "Main-Set-acoustic")

    def test_strips_leading_and_trailing_hyphens(self):
        self.assertEqual(recorder._sanitize_recording_name("  -- rehearsal -- "), "rehearsal")

    def test_raises_when_nothing_usable_is_left(self):
        with self.assertRaises(recorder.RecorderError):
            recorder._sanitize_recording_name("!!!")

    def test_truncates_long_names(self):
        self.assertEqual(len(recorder._sanitize_recording_name("a" * 100)), recorder.MAX_NAME_LENGTH)


class StartTests(RecorderTestCase):
    def _fake_proc(self, pid=None, exit_code=None, stderr=b""):
        # Use our own test-process pid by default: _read_state() filters out
        # any pid that isn't verifiably alive (via os.kill(pid, 0)), so a
        # made-up pid would make start()'s own state round-trip look broken.
        proc = MagicMock()
        proc.pid = pid if pid is not None else os.getpid()
        proc.poll.return_value = exit_code
        proc.stderr = MagicMock()
        proc.stderr.read.return_value = stderr
        return proc

    @patch("recorder.threading.Thread")
    @patch("recorder.subprocess.Popen")
    @patch("recorder.find_card_index", return_value=0)
    def test_start_writes_state_and_returns_it(self, mock_find, mock_popen, mock_thread):
        mock_popen.return_value = self._fake_proc()
        state = recorder.start()
        self.assertEqual(state["pid"], os.getpid())
        self.assertTrue(recorder.STATE_FILE.exists())
        self.assertEqual(recorder._read_state()["pid"], os.getpid())
        # a reaper thread must be started so arecord's exit gets collected
        # (this is the fix for the zombie-process bug found in production)
        mock_thread.assert_called_once()

    @patch("recorder.find_card_index", return_value=0)
    def test_start_raises_when_already_recording(self, mock_find):
        recorder._write_state({"pid": os.getpid(), "file": "x.wav", "started_at": time.time()})
        with self.assertRaises(recorder.RecorderError):
            recorder.start()

    @patch("recorder.disk_free_bytes", return_value=0)
    @patch("recorder.find_card_index", return_value=0)
    def test_start_raises_when_disk_full(self, mock_find, mock_disk):
        with self.assertRaises(recorder.RecorderError):
            recorder.start()

    @patch("recorder.find_card_index", side_effect=recorder.RecorderError("no card"))
    def test_start_raises_when_no_card(self, mock_find):
        with self.assertRaises(recorder.RecorderError):
            recorder.start()

    @patch("recorder.threading.Thread")
    @patch("recorder.subprocess.Popen")
    @patch("recorder.find_card_index", return_value=0)
    def test_start_raises_when_arecord_exits_immediately(self, mock_find, mock_popen, mock_thread):
        mock_popen.return_value = self._fake_proc(exit_code=1, stderr=b"device busy")
        with self.assertRaises(recorder.RecorderError):
            recorder.start()
        self.assertFalse(recorder.STATE_FILE.exists())

    @patch("recorder.threading.Thread")
    @patch("recorder.subprocess.Popen")
    @patch("recorder.find_card_index", return_value=0)
    def test_start_filename_has_no_label(self, mock_find, mock_popen, mock_thread):
        mock_popen.return_value = self._fake_proc()
        state = recorder.start()
        filename = Path(state["file"]).name
        self.assertRegex(filename, r"^xair-\d{8}-\d{6}\.wav$")


class StopTests(RecorderTestCase):
    def test_stop_raises_when_nothing_recording(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.stop()

    def test_stop_sends_sigint_and_reaps(self):
        # Real child process (not a mock) so the SIGINT + liveness-check path
        # that caused the zombie-process bug in production is truly exercised.
        # The reaper thread mirrors what start() does in production - without
        # it, the process would sit as a zombie (which os.kill(pid, 0) still
        # reports as "alive") and stop() would time out waiting for it, since
        # nothing but the parent calling wait() can actually reap a child.
        proc = subprocess.Popen(["sleep", "5"])
        threading.Thread(target=proc.wait, daemon=True).start()
        recorder._write_state({"pid": proc.pid, "file": "test.wav", "started_at": time.time()})
        result = recorder.stop(timeout=5.0)
        self.assertEqual(result["pid"], proc.pid)
        self.assertIn("duration_seconds", result)
        self.assertFalse(recorder.STATE_FILE.exists())

    def test_stop_raises_if_process_wont_die(self):
        # A pid that stays alive (never actually receives/honors the signal
        # in a way that ends it) must surface as an error, not hang forever.
        with patch("recorder._pid_alive", return_value=True):
            recorder._write_state({"pid": os.getpid(), "file": "test.wav", "started_at": time.time()})
            with patch("recorder.os.kill"):  # don't actually signal our own test process
                with self.assertRaises(recorder.RecorderError):
                    recorder.stop(timeout=0.3)


class StatusTests(RecorderTestCase):
    def test_status_idle(self):
        info = recorder.status()
        self.assertFalse(info["recording"])
        self.assertIn("free_minutes", info)
        self.assertIn("network_mode", info)

    def test_status_recording(self):
        f = recorder.RECORDINGS_DIR / "x.wav"
        recorder.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        recorder._write_state({"pid": os.getpid(), "file": str(f), "started_at": time.time() - 5})
        info = recorder.status()
        self.assertTrue(info["recording"])
        self.assertGreaterEqual(info["elapsed_seconds"], 5)
        self.assertEqual(info["file"], str(f))


class ListDeleteResolveTests(RecorderTestCase):
    def test_list_recordings_sorted_newest_first(self):
        self._touch("a.wav", mtime_offset=-10)
        self._touch("b.wav", mtime_offset=0)
        names = [f["name"] for f in recorder.list_recordings()]
        self.assertEqual(names, ["b.wav", "a.wav"])

    def test_list_recordings_empty_dir(self):
        self.assertEqual(recorder.list_recordings(), [])

    def test_list_recordings_missing_dir(self):
        recorder.RECORDINGS_DIR = self.tmp_path / "does-not-exist"
        self.assertEqual(recorder.list_recordings(), [])

    def test_delete_recording_removes_file(self):
        p = self._touch("del-me.wav")
        recorder.delete_recording("del-me.wav")
        self.assertFalse(p.exists())

    def test_delete_recording_raises_for_missing(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.delete_recording("nope.wav")

    def test_delete_recording_blocks_traversal(self):
        target = self._touch("passwd")  # simulate a real file outside RECORDINGS_DIR by name only
        with self.assertRaises(recorder.RecorderError):
            recorder.delete_recording("../../etc/passwd")
        self.assertTrue(target.exists())  # our unrelated file must be untouched

    def test_delete_recording_blocks_in_progress(self):
        p = self._touch("live.wav")
        recorder._write_state({"pid": os.getpid(), "file": str(p), "started_at": time.time()})
        with self.assertRaises(recorder.RecorderError):
            recorder.delete_recording("live.wav")
        self.assertTrue(p.exists())

    def test_resolve_recording_path_top_level(self):
        p = self._touch("top.wav")
        self.assertEqual(recorder.resolve_recording_path("top.wav"), p.resolve())

    def test_resolve_recording_path_nested_channel_file(self):
        sub = recorder.RECORDINGS_DIR / "top-channels"
        sub.mkdir(parents=True)
        p = sub / "top-ch01.wav"
        p.write_bytes(b"x")
        self.assertEqual(
            recorder.resolve_recording_path("top-channels/top-ch01.wav"), p.resolve()
        )

    def test_resolve_recording_path_blocks_traversal(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.resolve_recording_path("../../../etc/passwd")

    def test_resolve_recording_path_rejects_non_wav(self):
        p = recorder.RECORDINGS_DIR / "notes.txt"
        recorder.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        p.write_text("hi")
        with self.assertRaises(recorder.RecorderError):
            recorder.resolve_recording_path("notes.txt")

    def test_resolve_recording_path_rejects_missing(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.resolve_recording_path("missing.wav")

    def test_resolve_recording_path_accepts_mp3(self):
        p = self._touch("top-mix.mp3")
        self.assertEqual(recorder.resolve_recording_path("top-mix.mp3"), p.resolve())

    def test_resolve_recording_path_rejects_other_suffixes(self):
        p = recorder.RECORDINGS_DIR / "notes.json"
        recorder.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        p.write_text("{}")
        with self.assertRaises(recorder.RecorderError):
            recorder.resolve_recording_path("notes.json")


class RenameRecordingTests(RecorderTestCase):
    def test_renames_adding_a_label(self):
        self._touch("xair-20260101-120000.wav")
        new_name = recorder.rename_recording("xair-20260101-120000.wav", "Main Set!")
        self.assertEqual(new_name, "xair-20260101-120000-Main-Set.wav")
        self.assertTrue((recorder.RECORDINGS_DIR / new_name).is_file())
        self.assertFalse((recorder.RECORDINGS_DIR / "xair-20260101-120000.wav").exists())

    def test_renames_replacing_an_existing_label(self):
        self._touch("xair-20260101-120000-OldLabel.wav")
        new_name = recorder.rename_recording("xair-20260101-120000-OldLabel.wav", "NewLabel")
        self.assertEqual(new_name, "xair-20260101-120000-NewLabel.wav")

    def test_blank_name_clears_the_label(self):
        self._touch("xair-20260101-120000-OldLabel.wav")
        new_name = recorder.rename_recording("xair-20260101-120000-OldLabel.wav", "")
        self.assertEqual(new_name, "xair-20260101-120000.wav")

    def test_timestamp_is_never_changed(self):
        self._touch("xair-20260101-120000.wav")
        new_name = recorder.rename_recording("xair-20260101-120000.wav", "Set Two")
        self.assertTrue(new_name.startswith("xair-20260101-120000-"))

    def test_raises_for_missing_source(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording("nope.wav", "Label")

    def test_blocks_traversal(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording("../../etc/passwd", "Label")

    def test_raises_for_unrecognized_filename(self):
        self._touch("not-an-xair-recording.wav")
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording("not-an-xair-recording.wav", "Label")

    def test_raises_when_target_name_already_taken(self):
        self._touch("xair-20260101-120000.wav")
        self._touch("xair-20260101-120000-Taken.wav")
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording("xair-20260101-120000.wav", "Taken")

    def test_blocks_renaming_in_progress_recording(self):
        p = self._touch("xair-20260101-120000.wav")
        recorder._write_state({"pid": os.getpid(), "file": str(p), "started_at": time.time()})
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording("xair-20260101-120000.wav", "Label")

    def test_drops_stale_split_and_zip_cache_on_rename(self):
        self._touch("xair-20260101-120000.wav")
        channels_dir = recorder.RECORDINGS_DIR / "xair-20260101-120000-channels"
        channels_dir.mkdir()
        (channels_dir / "xair-20260101-120000-ch01.wav").write_bytes(b"x")
        zip_path = recorder.RECORDINGS_DIR / "xair-20260101-120000-channels.zip"
        zip_path.write_bytes(b"pk")
        mix_path = recorder.RECORDINGS_DIR / "xair-20260101-120000-mix.mp3"
        mix_path.write_bytes(b"id3")

        recorder.rename_recording("xair-20260101-120000.wav", "Renamed")

        self.assertFalse(channels_dir.exists())
        self.assertFalse(zip_path.exists())
        self.assertFalse(mix_path.exists())


class RenameRecordingGroupTests(RecorderTestCase):
    def test_single_part_behaves_like_rename_recording(self):
        self._touch("xair-20260101-120000.wav")
        new_names = recorder.rename_recording_group("20260101-120000", "Main Set!")
        self.assertEqual(new_names, ["xair-20260101-120000-Main-Set.wav"])

    def test_renames_every_part_with_a_numbered_suffix(self):
        self._touch("xair-20260101-120000-01.wav")
        self._touch("xair-20260101-120000-02.wav")
        new_names = recorder.rename_recording_group("20260101-120000", "Main Set")
        self.assertEqual(new_names, [
            "xair-20260101-120000-Main-Set-01.wav",
            "xair-20260101-120000-Main-Set-02.wav",
        ])
        for name in new_names:
            self.assertTrue((recorder.RECORDINGS_DIR / name).is_file())

    def test_renames_parts_even_if_one_was_already_individually_relabeled(self):
        self._touch("xair-20260101-120000-01.wav")
        self._touch("xair-20260101-120000-OldLabel.wav")
        new_names = recorder.rename_recording_group("20260101-120000", "New Label")
        self.assertEqual(new_names, [
            "xair-20260101-120000-New-Label-01.wav",
            "xair-20260101-120000-New-Label-02.wav",
        ])

    def test_blank_name_clears_the_label_but_keeps_numbering(self):
        self._touch("xair-20260101-120000-01.wav")
        self._touch("xair-20260101-120000-02.wav")
        new_names = recorder.rename_recording_group("20260101-120000", "")
        self.assertEqual(new_names, [
            "xair-20260101-120000-01.wav",
            "xair-20260101-120000-02.wav",
        ])

    def test_raises_for_missing_group(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording_group("20260101-120000", "Label")

    def test_raises_for_invalid_timestamp(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording_group("../../etc", "Label")

    def test_raises_when_target_name_already_taken_outside_group(self):
        self._touch("xair-20260101-120000-01.wav")
        self._touch("xair-20260101-120000-02.wav")
        self._touch("xair-20260101-120000-Taken-01.wav")
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording_group("20260101-120000", "Taken")

    def test_blocks_renaming_group_with_recording_in_progress(self):
        p = self._touch("xair-20260101-120000-01.wav")
        self._touch("xair-20260101-120000-02.wav")
        recorder._write_state({"pid": os.getpid(), "file": str(p), "started_at": time.time()})
        with self.assertRaises(recorder.RecorderError):
            recorder.rename_recording_group("20260101-120000", "Label")

    def test_drops_stale_caches_for_every_renamed_part(self):
        self._touch("xair-20260101-120000-01.wav")
        self._touch("xair-20260101-120000-02.wav")
        zip_path = recorder.RECORDINGS_DIR / "xair-20260101-120000-01-channels.zip"
        zip_path.write_bytes(b"pk")

        recorder.rename_recording_group("20260101-120000", "Renamed")

        self.assertFalse(zip_path.exists())


class SplitChannelsTests(RecorderTestCase):
    @patch("recorder.subprocess.run")
    def test_builds_one_ffmpeg_call_per_channel(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        src = self._touch("show.wav")
        outputs = recorder.split_channels(str(src))
        self.assertEqual(len(outputs), recorder.CHANNELS)
        self.assertEqual(mock_run.call_count, recorder.CHANNELS)
        first_cmd = mock_run.call_args_list[0].args[0]
        # regression check: -map_channel was removed from recent ffmpeg
        # builds and broke this feature in production - must not come back.
        self.assertNotIn("-map_channel", first_cmd)
        self.assertIn("pan=mono|c0=c0", first_cmd)
        self.assertIn("pcm_s24le", first_cmd)

    @patch("recorder.subprocess.run")
    def test_raises_on_ffmpeg_failure(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stderr="boom")
        src = self._touch("show.wav")
        with self.assertRaises(recorder.RecorderError):
            recorder.split_channels(str(src))

    def test_raises_for_missing_source(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.split_channels(str(recorder.RECORDINGS_DIR / "nope.wav"))


class SplitRecordingCachingTests(RecorderTestCase):
    def _write_channel_files(self, stem, content=b"x", mtime=None):
        channels_dir = recorder.RECORDINGS_DIR / f"{stem}-channels"
        channels_dir.mkdir(parents=True, exist_ok=True)
        for i in range(recorder.CHANNELS):
            p = channels_dir / f"{stem}-ch{i + 1:02d}.wav"
            p.write_bytes(content)
            if mtime is not None:
                os.utime(p, (mtime, mtime))
        return channels_dir

    @patch("recorder.split_channels")
    def test_reuses_fresh_cache_without_calling_ffmpeg(self, mock_split):
        self._touch("show.wav")
        self._write_channel_files("show")  # freshly created, newer than source
        result = recorder.split_recording("show.wav")
        mock_split.assert_not_called()
        self.assertEqual(len(result), recorder.CHANNELS)
        self.assertTrue(all(r.startswith("show-channels/") for r in result))

    @patch("recorder.split_channels")
    def test_resplits_when_cache_is_stale(self, mock_split):
        stale = time.time() - 1000
        self._write_channel_files("show", content=b"old", mtime=stale)
        self._touch("show.wav")  # freshly created -> newer than the stale cache
        mock_split.return_value = [
            str(recorder.RECORDINGS_DIR / "show-channels" / f"show-ch{i + 1:02d}.wav")
            for i in range(recorder.CHANNELS)
        ]
        result = recorder.split_recording("show.wav")
        mock_split.assert_called_once()
        self.assertEqual(len(result), recorder.CHANNELS)

    @patch("recorder.split_channels")
    def test_resplits_when_cache_incomplete(self, mock_split):
        self._touch("show.wav")
        self._write_channel_files("show")
        # delete one channel file so the cache is incomplete
        incomplete = sorted((recorder.RECORDINGS_DIR / "show-channels").glob("*.wav"))[0]
        incomplete.unlink()
        mock_split.return_value = [
            str(recorder.RECORDINGS_DIR / "show-channels" / f"show-ch{i + 1:02d}.wav")
            for i in range(recorder.CHANNELS)
        ]
        recorder.split_recording("show.wav")
        mock_split.assert_called_once()

    def test_raises_for_missing_source(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.split_recording("nope.wav")

    def test_blocks_traversal(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.split_recording("../../etc/passwd")


class ZipChannelsTests(RecorderTestCase):
    def _write_channel_files(self, stem, mtime=None):
        channels_dir = recorder.RECORDINGS_DIR / f"{stem}-channels"
        channels_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for i in range(recorder.CHANNELS):
            p = channels_dir / f"{stem}-ch{i + 1:02d}.wav"
            p.write_bytes(b"x")
            if mtime is not None:
                os.utime(p, (mtime, mtime))
            files.append(p)
        return files

    @patch("recorder.subprocess.run")
    def test_channel_has_signal_parses_max_volume(self, mock_run):
        mock_run.return_value = MagicMock(stderr="[Parsed_volumedetect_0]\nmax_volume: -3.2 dB\n")
        self.assertTrue(recorder._channel_has_signal(Path("ch01.wav")))

    @patch("recorder.subprocess.run")
    def test_channel_has_signal_false_when_silent(self, mock_run):
        mock_run.return_value = MagicMock(stderr="max_volume: -90.0 dB\n")
        self.assertFalse(recorder._channel_has_signal(Path("ch02.wav")))

    @patch("recorder.subprocess.run")
    def test_channel_has_signal_defaults_true_when_unparsable(self, mock_run):
        mock_run.return_value = MagicMock(stderr="no useful output here\n")
        self.assertTrue(recorder._channel_has_signal(Path("ch03.wav")))

    @patch("recorder._channel_has_signal")
    def test_zip_recording_excludes_silent_channels(self, mock_signal):
        self._touch("show.wav")
        files = self._write_channel_files("show")
        # only the first channel "has signal" - the rest should be left out
        mock_signal.side_effect = lambda p: p == files[0]
        rel = recorder.zip_recording("show.wav")
        self.assertEqual(rel, "show-channels.zip")
        import zipfile
        with zipfile.ZipFile(recorder.RECORDINGS_DIR / rel) as zf:
            self.assertEqual(zf.namelist(), [files[0].name])

    @patch("recorder._channel_has_signal", return_value=False)
    def test_zip_recording_keeps_all_if_everything_looks_silent(self, mock_signal):
        self._touch("show.wav")
        files = self._write_channel_files("show")
        rel = recorder.zip_recording("show.wav")
        import zipfile
        with zipfile.ZipFile(recorder.RECORDINGS_DIR / rel) as zf:
            self.assertEqual(len(zf.namelist()), len(files))

    @patch("recorder._build_zip")
    @patch("recorder._channel_has_signal")
    def test_zip_recording_reuses_fresh_cache(self, mock_signal, mock_build_zip):
        self._touch("show.wav")
        self._write_channel_files("show")
        zip_path = recorder.RECORDINGS_DIR / "show-channels.zip"
        zip_path.write_bytes(b"pk")
        rel = recorder.zip_recording("show.wav")
        self.assertEqual(rel, "show-channels.zip")
        mock_build_zip.assert_not_called()

    def test_zip_recording_raises_for_missing_source(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.zip_recording("nope.wav")

    def test_zip_recording_blocks_traversal(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.zip_recording("../../etc/passwd")


class ChannelMapTests(RecorderTestCase):
    def test_read_returns_defaults_when_missing(self):
        entries = recorder.read_channel_map()
        self.assertEqual(len(entries), recorder.CHANNELS)
        self.assertTrue(all(e == {
            "label": "", "include": True, "gain_db": 0.0, "pan": 0.0,
            "high_pass_hz": 0, "low_pass_hz": 0,
        } for e in entries))

    def test_write_then_read_round_trips(self):
        entries = recorder.default_channel_map()
        entries[0]["label"] = "Kick"
        entries[0]["gain_db"] = -3.0
        saved = recorder.write_channel_map(entries)
        self.assertEqual(saved[0]["label"], "Kick")
        self.assertEqual(recorder.read_channel_map()[0]["label"], "Kick")

    def test_write_rejects_wrong_length(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.write_channel_map(recorder.default_channel_map()[:-1])

    def test_read_falls_back_to_defaults_on_corrupt_json(self):
        recorder.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        recorder.CHANNEL_MAP_FILE.write_text("{not valid json")
        entries = recorder.read_channel_map()
        self.assertEqual(len(entries), recorder.CHANNELS)

    def test_read_falls_back_to_defaults_on_channel_count_mismatch(self):
        recorder.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        recorder.CHANNEL_MAP_FILE.write_text(json.dumps(recorder.default_channel_map()[:-1]))
        entries = recorder.read_channel_map()
        self.assertEqual(len(entries), recorder.CHANNELS)

    def test_sanitize_clamps_gain(self):
        entry = recorder._sanitize_channel_entry({"gain_db": 999})
        self.assertEqual(entry["gain_db"], recorder.GAIN_DB_RANGE[1])
        entry = recorder._sanitize_channel_entry({"gain_db": -999})
        self.assertEqual(entry["gain_db"], recorder.GAIN_DB_RANGE[0])

    def test_sanitize_clamps_pan(self):
        entry = recorder._sanitize_channel_entry({"pan": 5})
        self.assertEqual(entry["pan"], recorder.PAN_RANGE[1])
        entry = recorder._sanitize_channel_entry({"pan": -5})
        self.assertEqual(entry["pan"], recorder.PAN_RANGE[0])

    def test_sanitize_clamps_high_and_low_pass(self):
        entry = recorder._sanitize_channel_entry({"high_pass_hz": 99999, "low_pass_hz": 99999})
        self.assertEqual(entry["high_pass_hz"], recorder.HIGH_PASS_RANGE_HZ[1])
        self.assertEqual(entry["low_pass_hz"], recorder.LOW_PASS_RANGE_HZ[1])

    def test_sanitize_label_keeps_spaces_and_allows_blank(self):
        self.assertEqual(recorder._sanitize_label("Lead Vocal"), "Lead Vocal")
        self.assertEqual(recorder._sanitize_label("!!!"), "")
        self.assertEqual(recorder._sanitize_label(""), "")

    def test_sanitize_label_truncates(self):
        self.assertEqual(len(recorder._sanitize_label("a" * 100)), recorder.MAX_NAME_LENGTH)


class ChannelMapPresetTests(RecorderTestCase):
    def test_list_empty_when_none_saved(self):
        self.assertEqual(recorder.list_channel_map_presets(), [])

    def test_save_then_list_and_appears_sorted(self):
        recorder.save_channel_map_preset("Zebra", recorder.default_channel_map())
        recorder.save_channel_map_preset("Acoustic", recorder.default_channel_map())
        self.assertEqual(recorder.list_channel_map_presets(), ["Acoustic", "Zebra"])

    def test_save_sanitizes_entries_and_name(self):
        entries = recorder.default_channel_map()
        entries[0]["label"] = "Kick"
        entries[0]["gain_db"] = 999
        result = recorder.save_channel_map_preset("  Full Band!!  ", entries)
        self.assertEqual(result["name"], "Full Band")
        self.assertEqual(result["entries"][0]["label"], "Kick")
        self.assertEqual(result["entries"][0]["gain_db"], recorder.GAIN_DB_RANGE[1])

    def test_save_rejects_blank_name(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.save_channel_map_preset("!!!", recorder.default_channel_map())

    def test_save_rejects_wrong_length(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.save_channel_map_preset("Test", recorder.default_channel_map()[:-1])

    def test_save_overwrites_existing_preset(self):
        recorder.save_channel_map_preset("Test", recorder.default_channel_map())
        entries = recorder.default_channel_map()
        entries[0]["label"] = "Overwritten"
        recorder.save_channel_map_preset("Test", entries)
        self.assertEqual(recorder.list_channel_map_presets(), ["Test"])

    def test_apply_makes_preset_the_active_map(self):
        entries = recorder.default_channel_map()
        entries[0]["label"] = "Kick"
        recorder.save_channel_map_preset("Full Band", entries)
        applied = recorder.apply_channel_map_preset("Full Band")
        self.assertEqual(applied[0]["label"], "Kick")
        self.assertEqual(recorder.read_channel_map()[0]["label"], "Kick")

    def test_apply_missing_preset_raises(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.apply_channel_map_preset("No Such Preset")

    def test_delete_removes_preset(self):
        recorder.save_channel_map_preset("Test", recorder.default_channel_map())
        recorder.delete_channel_map_preset("Test")
        self.assertEqual(recorder.list_channel_map_presets(), [])

    def test_delete_missing_preset_raises(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.delete_channel_map_preset("No Such Preset")


class BuildMixdownFiltergraphTests(unittest.TestCase):
    def _map(self, overrides):
        entries = recorder.default_channel_map()
        for i, values in overrides.items():
            entries[i].update(values)
        return entries

    def test_excluded_channel_has_no_extraction_node_and_is_not_mixed(self):
        channel_map = self._map({0: {"include": False}})
        fg = recorder.build_mixdown_filtergraph(channel_map, 2)
        self.assertNotIn("c0=c0[raw0]", fg)
        self.assertNotIn("[m0]", fg)
        self.assertIn("inputs=1", fg)

    def test_included_channel_gets_highpass_lowpass_gain(self):
        channel_map = self._map({0: {"high_pass_hz": 80, "low_pass_hz": 12000, "gain_db": 3.0}})
        fg = recorder.build_mixdown_filtergraph(channel_map, 1)
        self.assertIn("highpass=f=80", fg)
        self.assertIn("lowpass=f=12000", fg)
        self.assertIn("volume=3.0dB", fg)

    def test_pan_coefficients_at_extremes_and_center(self):
        for pan, left, right in [(-1.0, 1.0, 0.0), (0.0, 1.0, 1.0), (1.0, 0.0, 1.0)]:
            channel_map = self._map({0: {"pan": pan}})
            fg = recorder.build_mixdown_filtergraph(channel_map, 1)
            self.assertIn(f"c0={left}*c0|c1={right}*c0", fg)

    def test_amix_input_count_matches_included_channels(self):
        channel_map = self._map({0: {"include": False}, 1: {"include": False}})
        fg = recorder.build_mixdown_filtergraph(channel_map, 4)
        self.assertIn("amix=inputs=2:normalize=0", fg)

    def test_all_excluded_raises(self):
        channel_map = [dict(e, include=False) for e in recorder.default_channel_map()]
        with self.assertRaises(recorder.RecorderError):
            recorder.build_mixdown_filtergraph(channel_map, len(channel_map))

    def test_single_included_channel_does_not_crash(self):
        channel_map = self._map({0: {"include": True}, 1: {"include": False}})
        fg = recorder.build_mixdown_filtergraph(channel_map, 2)
        self.assertIn("amix=inputs=1:normalize=0", fg)

    def test_ends_with_loudnorm_and_named_output_pad(self):
        channel_map = self._map({})
        fg = recorder.build_mixdown_filtergraph(channel_map, 2)
        self.assertIn("loudnorm", fg)
        self.assertTrue(fg.endswith("[out]"))

    def test_build_mixdown_command_maps_output_pad_and_uses_mp3_encoder(self):
        channel_map = recorder.default_channel_map()
        cmd = recorder.build_mixdown_command(Path("in.wav"), Path("out.mp3"), channel_map)
        self.assertIn("-map", cmd)
        self.assertEqual(cmd[cmd.index("-map") + 1], "[out]")
        self.assertIn("libmp3lame", cmd)
        self.assertEqual(cmd[-1], "out.mp3")


class MixdownChannelsTests(RecorderTestCase):
    @patch("recorder.subprocess.run")
    def test_success_returns_output_path(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        src = self._touch("show.wav")
        out = recorder.mixdown_channels(str(src))
        self.assertTrue(out.endswith("show-mix.mp3"))

    @patch("recorder.subprocess.run")
    def test_raises_on_ffmpeg_failure(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stderr="boom")
        src = self._touch("show.wav")
        with self.assertRaises(recorder.RecorderError):
            recorder.mixdown_channels(str(src))

    def test_raises_for_missing_source(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.mixdown_channels(str(recorder.RECORDINGS_DIR / "nope.wav"))


class MixdownRecordingCachingTests(RecorderTestCase):
    @patch("recorder.mixdown_channels")
    def test_reuses_fresh_cache_without_calling_ffmpeg(self, mock_mixdown):
        self._touch("show.wav")
        (recorder.RECORDINGS_DIR / "show-mix.mp3").write_bytes(b"id3")
        result = recorder.mixdown_recording("show.wav")
        self.assertEqual(result, "show-mix.mp3")
        mock_mixdown.assert_not_called()

    @patch("recorder.mixdown_channels")
    def test_resplits_when_cache_is_stale_vs_source(self, mock_mixdown):
        stale = time.time() - 1000
        mix_path = recorder.RECORDINGS_DIR / "show-mix.mp3"
        recorder.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        mix_path.write_bytes(b"id3")
        os.utime(mix_path, (stale, stale))
        self._touch("show.wav")  # freshly created -> newer than the stale mixdown

        recorder.mixdown_recording("show.wav")
        mock_mixdown.assert_called_once()

    @patch("recorder.mixdown_channels")
    def test_regenerates_when_channel_map_is_newer_than_cached_mixdown(self, mock_mixdown):
        # The one cache-invalidation rule unique to mixdown: a fresh-vs-source
        # mixdown must still be considered stale if the global channel map
        # was saved more recently than it - re-saving the map must invalidate
        # every recording's cached mixdown, not just the one being viewed.
        self._touch("show.wav")
        mix_path = recorder.RECORDINGS_DIR / "show-mix.mp3"
        mix_path.write_bytes(b"id3")
        future = time.time() + 1000
        recorder.CHANNEL_MAP_FILE.write_text("[]")
        os.utime(recorder.CHANNEL_MAP_FILE, (future, future))

        recorder.mixdown_recording("show.wav")
        mock_mixdown.assert_called_once()

    def test_raises_for_missing_source(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.mixdown_recording("nope.wav")

    def test_blocks_traversal(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.mixdown_recording("../../etc/passwd")


class NetworkTests(RecorderTestCase):
    @patch("recorder.subprocess.run")
    def test_network_mode_home_for_any_non_ap_connection(self, mock_run):
        # No connection name is hardcoded - literally any active connection
        # on the WiFi device that isn't our own AP profile counts as "home".
        mock_run.return_value = MagicMock(stdout="some-random-network-name:wlan0\nlo:lo\n")
        self.assertEqual(recorder.network_mode(), "home")

    @patch("recorder.subprocess.run")
    def test_network_mode_venue(self, mock_run):
        mock_run.return_value = MagicMock(stdout=f"{recorder.AP_CONN_NAME}:wlan0\n")
        self.assertEqual(recorder.network_mode(), "venue")

    @patch("recorder.subprocess.run")
    def test_network_mode_unknown_when_nothing_active_on_wifi_device(self, mock_run):
        mock_run.return_value = MagicMock(stdout="othernet:eth0\n")
        self.assertEqual(recorder.network_mode(), "unknown")

    @patch("recorder.subprocess.run", side_effect=FileNotFoundError())
    def test_network_mode_unknown_when_nmcli_missing(self, mock_run):
        self.assertEqual(recorder.network_mode(), "unknown")

    def test_switch_network_rejects_invalid_mode(self):
        with self.assertRaises(recorder.RecorderError):
            recorder.switch_network("nowhere")

    @patch("recorder.subprocess.run")
    def test_switch_network_raises_on_script_failure(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stderr="nmcli error")
        with self.assertRaises(recorder.RecorderError):
            recorder.switch_network("home")

    @patch("recorder.subprocess.run")
    def test_switch_network_success_runs_correct_script(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        recorder.switch_network("venue")
        cmd = mock_run.call_args.args[0]
        self.assertIn("sudo", cmd)
        self.assertTrue(cmd[1].endswith("venue-mode.sh"))
        self.assertEqual(cmd[2], recorder.WIFI_DEVICE)


class DeviceConfigEnvVarTests(unittest.TestCase):
    """CARD_NAME/CHANNELS are read at import time, so overriding them for a
    different X-Air device (XR12/XR16/X18/...) requires a fresh interpreter -
    exercise that real import path via subprocess rather than monkeypatching
    the already-imported module."""

    def test_defaults_when_unset(self):
        out = subprocess.run(
            [sys.executable, "-c", "import recorder; print(recorder.CARD_NAME, recorder.CHANNELS)"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        self.assertEqual(out, "XR18 18")

    def test_env_vars_override_for_a_different_device(self):
        env = dict(os.environ, XAIR_CARD_NAME="XR16", XAIR_CHANNELS="16")
        out = subprocess.run(
            [sys.executable, "-c", "import recorder; print(recorder.CARD_NAME, recorder.CHANNELS)"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True, text=True, check=True, env=env,
        ).stdout.strip()
        self.assertEqual(out, "XR16 16")

    def test_sample_format_and_rate_are_fixed_not_configurable(self):
        # Deliberate: verified against a real XR18, the device hard-rejects
        # any format but S24_3LE and silently ignores any rate but 48000Hz,
        # so these are constants, not environment-variable overrides like
        # CARD_NAME/CHANNELS. This guards against that regressing.
        env = dict(os.environ, XAIR_SAMPLE_FORMAT="S16_LE", XAIR_SAMPLE_RATE="44100")
        out = subprocess.run(
            [sys.executable, "-c",
             "import recorder; print(recorder.SAMPLE_FORMAT, recorder.SAMPLE_RATE, recorder.BYTES_PER_SAMPLE)"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True, text=True, check=True, env=env,
        ).stdout.strip()
        self.assertEqual(out, "S24_3LE 48000 3")


if __name__ == "__main__":
    unittest.main()
