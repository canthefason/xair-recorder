#!/usr/bin/env python3
"""Integration tests for webui.py's HTTP routing.

A real ThreadingHTTPServer is started on an ephemeral localhost port so the
actual request parsing/routing/status-code/header logic is exercised end to
end; the `recorder` module's functions (which would otherwise shell out to
arecord/ffmpeg/nmcli) are mocked at the call sites webui.py uses.
"""
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import recorder  # noqa: E402
import webui  # noqa: E402


class WebUITestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), webui.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _request(self, path, method="GET", data=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, method=method, data=data)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def _json_request(self, path, method="GET", data=None):
        status, headers, body = self._request(path, method=method, data=data)
        return status, json.loads(body.decode())


class BasicRoutesTests(WebUITestCase):
    def test_index_serves_html_with_utf8_charset(self):
        status, headers, body = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("charset=utf-8", headers.get("Content-Type", ""))
        self.assertIn(b"X Air Recorder", body)

    def test_unknown_route_is_404(self):
        status, body = self._json_request("/nope")
        self.assertEqual(status, 404)
        self.assertIn("error", body)

    @patch("webui.recorder.status")
    def test_status_endpoint_proxies_recorder_status(self, mock_status):
        mock_status.return_value = {"recording": False, "free_minutes": 10.0, "network_mode": "home"}
        status, body = self._json_request("/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["network_mode"], "home")

    def test_logo_served_when_present(self):
        status, headers, body = self._request("/logo.svg")
        # The repo ships a real assets/logo.svg, so this should succeed as-is.
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/svg+xml")

    @patch("webui.LOGO_PATH", Path("/nonexistent/logo.svg"))
    def test_logo_missing_is_404_not_a_crash(self):
        status, body = self._json_request("/logo.svg")
        self.assertEqual(status, 404)


class StartStopTests(WebUITestCase):
    @patch("webui.recorder.start")
    def test_start_success(self, mock_start):
        mock_start.return_value = {"pid": 1, "file": "x.wav", "started_at": 0}
        status, body = self._json_request("/start", method="POST", data=b"")
        self.assertEqual(status, 200)
        self.assertEqual(body["pid"], 1)

    @patch("webui.recorder.start", side_effect=recorder.RecorderError("a recording is already in progress"))
    def test_start_conflict_returns_400_with_message(self, mock_start):
        status, body = self._json_request("/start", method="POST", data=b"")
        self.assertEqual(status, 400)
        self.assertIn("already in progress", body["error"])

    @patch("webui.recorder.stop")
    def test_stop_success(self, mock_stop):
        mock_stop.return_value = {"pid": 1, "duration_seconds": 5.0}
        status, body = self._json_request("/stop", method="POST", data=b"")
        self.assertEqual(status, 200)

    @patch("webui.recorder.stop", side_effect=recorder.RecorderError("no recording in progress"))
    def test_stop_when_idle_returns_400(self, mock_stop):
        status, body = self._json_request("/stop", method="POST", data=b"")
        self.assertEqual(status, 400)


class RecordingsRoutesTests(WebUITestCase):
    @patch("webui.recorder.list_recordings")
    def test_list_recordings(self, mock_list):
        mock_list.return_value = [{"name": "a.wav", "size_bytes": 1, "modified": 0}]
        status, body = self._json_request("/recordings")
        self.assertEqual(status, 200)
        self.assertEqual(body[0]["name"], "a.wav")

    @patch("webui.recorder.resolve_recording_path")
    def test_download_recording_streams_file_with_correct_headers(self, mock_resolve):
        tmp = Path(tempfile.mkstemp(suffix=".wav")[1])
        try:
            tmp.write_bytes(b"RIFF-fake-wav-data")
            mock_resolve.return_value = tmp
            status, headers, body = self._request(f"/recordings/{tmp.name}")
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Content-Type"), "audio/wav")
            self.assertIn(f'filename="{tmp.name}"', headers.get("Content-Disposition", ""))
            self.assertEqual(body, b"RIFF-fake-wav-data")
        finally:
            tmp.unlink()

    @patch("webui.recorder.resolve_recording_path", side_effect=recorder.RecorderError("recording not found: x"))
    def test_download_missing_recording_is_404(self, mock_resolve):
        status, body = self._json_request("/recordings/missing.wav")
        self.assertEqual(status, 404)

    @patch("webui.recorder.delete_recording")
    def test_delete_recording_calls_through_with_decoded_name(self, mock_delete):
        status, body = self._json_request("/recordings/my%20file.wav", method="DELETE")
        self.assertEqual(status, 200)
        mock_delete.assert_called_once_with("my file.wav")

    @patch("webui.recorder.delete_recording", side_effect=recorder.RecorderError("cannot delete a recording that is currently in progress"))
    def test_delete_in_progress_recording_returns_400(self, mock_delete):
        status, body = self._json_request("/recordings/live.wav", method="DELETE")
        self.assertEqual(status, 400)

    def test_delete_non_recordings_path_is_404(self):
        status, body = self._json_request("/other", method="DELETE")
        self.assertEqual(status, 404)

    @patch("webui.recorder.split_recording")
    def test_split_recording(self, mock_split):
        mock_split.return_value = ["a-channels/a-ch01.wav", "a-channels/a-ch02.wav"]
        status, body = self._json_request("/recordings/a.wav/split", method="POST", data=b"")
        self.assertEqual(status, 200)
        self.assertEqual(body["files"], mock_split.return_value)
        mock_split.assert_called_once_with("a.wav")

    @patch("webui.recorder.split_recording", side_effect=recorder.RecorderError("recording not found: a.wav"))
    def test_split_missing_recording_returns_400(self, mock_split):
        status, body = self._json_request("/recordings/a.wav/split", method="POST", data=b"")
        self.assertEqual(status, 400)

    @patch("webui.recorder.zip_recording")
    def test_zip_recording(self, mock_zip):
        mock_zip.return_value = "a-channels.zip"
        status, body = self._json_request("/recordings/a.wav/zip", method="POST", data=b"")
        self.assertEqual(status, 200)
        self.assertEqual(body["file"], "a-channels.zip")
        mock_zip.assert_called_once_with("a.wav")

    @patch("webui.recorder.zip_recording", side_effect=recorder.RecorderError("recording not found: a.wav"))
    def test_zip_missing_recording_returns_400(self, mock_zip):
        status, body = self._json_request("/recordings/a.wav/zip", method="POST", data=b"")
        self.assertEqual(status, 400)

    @patch("webui.recorder.resolve_recording_path")
    def test_download_zip_has_zip_content_type(self, mock_resolve):
        tmp = Path(tempfile.mkstemp(suffix=".zip")[1])
        try:
            tmp.write_bytes(b"PK-fake-zip-data")
            mock_resolve.return_value = tmp
            status, headers, body = self._request(f"/recordings/{tmp.name}")
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Content-Type"), "application/zip")
        finally:
            tmp.unlink()

    @patch("webui.recorder.rename_recording")
    def test_rename_recording_passes_name_from_json_body(self, mock_rename):
        mock_rename.return_value = "xair-20260101-120000-NewLabel.wav"
        body = json.dumps({"name": "NewLabel"}).encode()
        status, resp_body = self._json_request(
            "/recordings/xair-20260101-120000.wav/rename", method="POST", data=body
        )
        self.assertEqual(status, 200)
        self.assertEqual(resp_body["name"], "xair-20260101-120000-NewLabel.wav")
        mock_rename.assert_called_once_with("xair-20260101-120000.wav", "NewLabel")

    @patch("webui.recorder.rename_recording")
    def test_rename_recording_with_no_body_passes_none(self, mock_rename):
        mock_rename.return_value = "xair-20260101-120000.wav"
        status, resp_body = self._json_request(
            "/recordings/xair-20260101-120000.wav/rename", method="POST", data=b""
        )
        self.assertEqual(status, 200)
        mock_rename.assert_called_once_with("xair-20260101-120000.wav", None)

    @patch("webui.recorder.rename_recording", side_effect=recorder.RecorderError("recording not found: a.wav"))
    def test_rename_missing_recording_returns_400(self, mock_rename):
        status, body = self._json_request("/recordings/a.wav/rename", method="POST", data=b"")
        self.assertEqual(status, 400)

    @patch("webui.recorder.rename_recording_group")
    def test_rename_recording_group_passes_name_from_json_body(self, mock_rename):
        mock_rename.return_value = [
            "xair-20260101-120000-NewLabel-01.wav",
            "xair-20260101-120000-NewLabel-02.wav",
        ]
        body = json.dumps({"name": "NewLabel"}).encode()
        status, resp_body = self._json_request(
            "/recording-groups/20260101-120000/rename", method="POST", data=body
        )
        self.assertEqual(status, 200)
        self.assertEqual(resp_body["files"], mock_rename.return_value)
        mock_rename.assert_called_once_with("20260101-120000", "NewLabel")

    @patch("webui.recorder.rename_recording_group", side_effect=recorder.RecorderError("recording not found: 20260101-120000"))
    def test_rename_recording_group_missing_returns_400(self, mock_rename):
        status, body = self._json_request("/recording-groups/20260101-120000/rename", method="POST", data=b"")
        self.assertEqual(status, 400)

    @patch("webui.recorder.mixdown_recording")
    def test_mixdown_recording(self, mock_mixdown):
        mock_mixdown.return_value = "a-mix.mp3"
        status, body = self._json_request("/recordings/a.wav/mixdown", method="POST", data=b"")
        self.assertEqual(status, 200)
        self.assertEqual(body["file"], "a-mix.mp3")
        mock_mixdown.assert_called_once_with("a.wav")

    @patch("webui.recorder.mixdown_recording", side_effect=recorder.RecorderError("recording not found: a.wav"))
    def test_mixdown_missing_recording_returns_400(self, mock_mixdown):
        status, body = self._json_request("/recordings/a.wav/mixdown", method="POST", data=b"")
        self.assertEqual(status, 400)

    @patch("webui.recorder.resolve_recording_path")
    def test_download_mp3_has_audio_mpeg_content_type(self, mock_resolve):
        tmp = Path(tempfile.mkstemp(suffix=".mp3")[1])
        try:
            tmp.write_bytes(b"ID3-fake-mp3-data")
            mock_resolve.return_value = tmp
            status, headers, body = self._request(f"/recordings/{tmp.name}")
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Content-Type"), "audio/mpeg")
        finally:
            tmp.unlink()


class ChannelMapRoutesTests(WebUITestCase):
    @patch("webui.recorder.read_channel_map")
    def test_get_channel_map_proxies_recorder(self, mock_read):
        mock_read.return_value = [{"label": "Kick"}]
        status, body = self._json_request("/channel-map")
        self.assertEqual(status, 200)
        self.assertEqual(body, [{"label": "Kick"}])

    @patch("webui.recorder.write_channel_map")
    def test_post_channel_map_passes_parsed_body(self, mock_write):
        mock_write.return_value = [{"label": "Kick", "gain_db": 0.0}]
        body = json.dumps([{"label": "Kick", "gain_db": 0.0}]).encode()
        status, resp_body = self._json_request("/channel-map", method="POST", data=body)
        self.assertEqual(status, 200)
        self.assertEqual(resp_body, [{"label": "Kick", "gain_db": 0.0}])
        mock_write.assert_called_once_with([{"label": "Kick", "gain_db": 0.0}])

    @patch("webui.recorder.write_channel_map", side_effect=recorder.RecorderError("channel map must have exactly 18 entries"))
    def test_post_invalid_channel_map_returns_400(self, mock_write):
        status, body = self._json_request("/channel-map", method="POST", data=b"[]")
        self.assertEqual(status, 400)


class ChannelMapPresetRoutesTests(WebUITestCase):
    @patch("webui.recorder.list_channel_map_presets")
    def test_get_presets_proxies_recorder(self, mock_list):
        mock_list.return_value = ["Acoustic", "Full Band"]
        status, body = self._json_request("/channel-map/presets")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"names": ["Acoustic", "Full Band"]})

    @patch("webui.recorder.save_channel_map_preset")
    def test_post_presets_saves_name_and_entries(self, mock_save):
        mock_save.return_value = {"name": "Full Band", "entries": [{"label": "Kick"}]}
        body = json.dumps({"name": "Full Band", "entries": [{"label": "Kick"}]}).encode()
        status, resp_body = self._json_request("/channel-map/presets", method="POST", data=body)
        self.assertEqual(status, 200)
        self.assertEqual(resp_body, {"name": "Full Band", "entries": [{"label": "Kick"}]})
        mock_save.assert_called_once_with("Full Band", [{"label": "Kick"}])

    @patch("webui.recorder.save_channel_map_preset", side_effect=recorder.RecorderError("preset name must contain at least one letter, digit, space, '-' or '_'"))
    def test_post_invalid_preset_name_returns_400(self, mock_save):
        body = json.dumps({"name": "!!!", "entries": []}).encode()
        status, resp_body = self._json_request("/channel-map/presets", method="POST", data=body)
        self.assertEqual(status, 400)

    @patch("webui.recorder.apply_channel_map_preset")
    def test_post_apply_decodes_name_and_returns_map(self, mock_apply):
        mock_apply.return_value = [{"label": "Kick"}]
        status, body = self._json_request("/channel-map/presets/Full%20Band/apply", method="POST", data=b"")
        self.assertEqual(status, 200)
        self.assertEqual(body, [{"label": "Kick"}])
        mock_apply.assert_called_once_with("Full Band")

    @patch("webui.recorder.apply_channel_map_preset", side_effect=recorder.RecorderError("no such preset: Missing"))
    def test_post_apply_missing_preset_returns_400(self, mock_apply):
        status, body = self._json_request("/channel-map/presets/Missing/apply", method="POST", data=b"")
        self.assertEqual(status, 400)

    @patch("webui.recorder.delete_channel_map_preset")
    def test_delete_preset_decodes_name(self, mock_delete):
        status, body = self._json_request("/channel-map/presets/Full%20Band", method="DELETE")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "deleted"})
        mock_delete.assert_called_once_with("Full Band")

    @patch("webui.recorder.delete_channel_map_preset", side_effect=recorder.RecorderError("no such preset: Missing"))
    def test_delete_missing_preset_returns_400(self, mock_delete):
        status, body = self._json_request("/channel-map/presets/Missing", method="DELETE")
        self.assertEqual(status, 400)


class NetworkSwitchTests(WebUITestCase):
    @patch("webui.threading.Timer")
    def test_venue_mode_replies_immediately_and_schedules_switch(self, mock_timer_cls):
        status, body = self._json_request("/venue-mode", method="POST", data=b"")
        self.assertEqual(status, 200)
        self.assertIn("venue", body["message"])
        # The switch must be deferred (not run inline in the request handler),
        # since it can tear down the very network carrying this response.
        mock_timer_cls.assert_called_once()
        delay, fn = mock_timer_cls.call_args.args[0], mock_timer_cls.call_args.args[1]
        self.assertEqual(delay, 2.0)
        self.assertEqual(fn, webui._switch_network_safe)

    @patch("webui.threading.Timer")
    def test_home_mode_replies_immediately_and_schedules_switch(self, mock_timer_cls):
        status, body = self._json_request("/home-mode", method="POST", data=b"")
        self.assertEqual(status, 200)
        self.assertIn("home", body["message"])
        mock_timer_cls.assert_called_once()

    @patch("webui.recorder.switch_network", side_effect=recorder.RecorderError("switch to venue failed: boom"))
    def test_switch_network_safe_swallows_errors_and_logs(self, mock_switch):
        # Must never raise - it runs on a background Timer thread with no
        # caller left to catch an exception.
        try:
            webui._switch_network_safe("venue")
        except Exception as exc:  # noqa: BLE001
            self.fail(f"_switch_network_safe raised {exc!r} instead of swallowing it")


if __name__ == "__main__":
    unittest.main()
