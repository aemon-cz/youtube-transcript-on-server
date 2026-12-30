"""Offline tests: a small local HTTP server plays the Apify API. No token, no internet, no cost.

Run from the repository root: python -m unittest discover -s tests
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import threading
import types
import unittest
import urllib.parse
import warnings
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1"

import youtube_transcript_on_server as yt  # noqa: E402

TOKEN = "test-token-not-real"
VIDEO = "jNQXAC9IVRw"
OTHER = "aircAruvnKk"


def link(video_id):
    return f"https://www.youtube.com/watch?v={video_id}"


def ok_row(video_id=VIDEO, input_url=None, language="en", kind="manual", tracks=("en", "de")):
    return {
        "status": "ok",
        "url": link(video_id),
        "inputUrl": input_url or link(video_id),
        "videoId": video_id,
        "title": f"Title {video_id}",
        "channel": "Channel",
        "language": language,
        "captionType": kind,
        "captionLanguages": list(tracks),
        "text": "Hello there. Žluťoučký kůň",
        "segments": [
            {"start": 1.2, "end": 3.36, "text": "Hello there."},
            {"start": 3661.5, "end": 3662, "text": "Žluťoučký kůň"},
        ],
    }


def error_row(code="NO_CAPTIONS", video_id=OTHER):
    return {
        "status": "error",
        "url": link(video_id),
        "inputUrl": link(video_id),
        "videoId": video_id,
        "title": None,
        "errorCode": code,
        "error": "The video has no captions.",
    }


class FakeApify:
    """Answers like the four endpoints the module uses, and records every request."""

    def __init__(self):
        self.rows = []
        self.found = None  # videos in STATS; None = no STATS record
        self.statuses = ["RUNNING", "SUCCEEDED"]  # status of the new run, then one per poll
        self.fail_next = []  # (path part, HTTP status, body) answered once each, in order
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fake.handle(self)

            do_POST = do_GET

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def run_object(self):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {
            "data": {
                "id": "run1",
                "status": status,
                "statusMessage": "The message of the run",
                "defaultDatasetId": "data1",
                "defaultKeyValueStoreId": "store1",
                "chargedEventCounts": {"apify-actor-start": 1, "transcript": len(self.rows)},
            }
        }

    def handle(self, request):
        size = int(request.headers.get("Content-Length") or 0)
        url = urllib.parse.urlsplit(request.path)
        query = {key: values[0] for key, values in urllib.parse.parse_qs(url.query).items()}
        body = json.loads(request.rfile.read(size)) if size else None
        self.requests.append(
            {
                "method": request.command,
                "path": url.path,
                "raw": request.path,
                "query": query,
                "body": body,
                "auth": request.headers.get("Authorization"),
            }
        )
        for failure in self.fail_next:
            if failure[0] in url.path:
                self.fail_next.remove(failure)
                return self.answer(request, failure[1], failure[2])
        if url.path.endswith("/runs") or url.path.startswith("/actor-runs/"):
            return self.answer(request, 201 if request.command == "POST" else 200, self.run_object())
        if url.path.startswith("/datasets/"):
            start = int(query["offset"])
            return self.answer(request, 200, self.rows[start : start + int(query["limit"])])
        if url.path.endswith("/records/STATS") and self.found is not None:
            return self.answer(request, 200, {"videos": self.found})
        return self.answer(request, 404, {"error": {"type": "record-not-found", "message": "Not found"}})

    def answer(self, request, status, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        request.send_response(status)
        if status == 302:
            request.send_header("Location", body.decode())
        request.send_header("Content-Length", str(len(data)))
        request.end_headers()
        request.wfile.write(data)

    def sent(self, part):
        return [r for r in self.requests if part in r["path"]]


class Case(unittest.TestCase):
    def setUp(self):
        self.api = FakeApify()
        self.addCleanup(self.api.close)
        for patch in (
            mock.patch.object(yt, "API_URL", self.api.url),
            mock.patch.object(yt.time, "sleep"),
            mock.patch.dict(os.environ, {"APIFY_TOKEN": TOKEN}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def nothing_sent(self):
        self.assertEqual(self.api.requests, [])


class Fetch(Case):
    def test_same_shape_as_the_free_library(self):
        self.api.rows = [ok_row(kind="auto")]
        t = yt.fetch(VIDEO)
        self.assertEqual((t.video_id, t.language_code, t.is_generated), (VIDEO, "en", True))
        self.assertEqual(len(t), 2)
        self.assertEqual((t[0].text, t[0].start, t[0].duration), ("Hello there.", 1.2, 2.16))
        self.assertEqual([s.text for s in t], ["Hello there.", "Žluťoučký kůň"])
        self.assertEqual(t.to_raw_data()[0], {"text": "Hello there.", "start": 1.2, "duration": 2.16})
        self.assertEqual(t.text, "Hello there. Žluťoučký kůň")

    def test_request_has_the_cap_and_hides_the_token(self):
        self.api.rows = [ok_row()]
        yt.fetch(VIDEO)
        start = self.api.requests[0]
        self.assertEqual((start["method"], start["path"]), ("POST", "/actors/aemon~youtube-transcript-scraper/runs"))
        self.assertEqual(start["query"], {"timeout": "300", "maxTotalChargeUsd": "0.05"})
        self.assertEqual(start["body"], {"urls": [link(VIDEO)], "maxVideosPerChannel": 1})
        self.assertTrue(all(r["auth"] == f"Bearer {TOKEN}" for r in self.api.requests))
        self.assertFalse([r for r in self.api.requests if TOKEN in r["raw"]])

    def test_own_cap_token_and_language(self):
        self.api.rows = [ok_row(language="pt-BR")]
        yt.fetch(VIDEO, ["pt-BR", "en"], max_charge_usd=0.01, token=" other-token\n")
        start = self.api.requests[0]
        self.assertEqual(start["query"]["maxTotalChargeUsd"], "0.01")
        self.assertEqual(start["body"]["language"], "pt-BR")
        self.assertEqual(start["auth"], "Bearer other-token")

    def test_every_kind_of_video_link(self):
        for value in (
            VIDEO,
            f"https://www.youtube.com/watch?v={VIDEO}&t=10s&list=PL123",
            f"youtube.com/watch?v={VIDEO}",
            f"https://youtu.be/{VIDEO}?si=abc",
            f"https://m.youtube.com/shorts/{VIDEO}",
            f"https://www.youtube.com/live/{VIDEO}",
            f"https://www.youtube-nocookie.com/embed/{VIDEO}",
            f"HTTPS://WWW.YOUTUBE.COM/watch?v={VIDEO}",
        ):
            with self.subTest(value):
                self.assertEqual(yt._parse_link(value), ("video", link(VIDEO)))

    def test_wrong_input_costs_nothing(self):
        for value in ("https://www.youtube.com/@channel", "https://www.youtube.com/playlist?list=PL1",
                      "https://example.com/watch?v=" + VIDEO, "https://notyoutube.com/watch?v=" + VIDEO,
                      "https://www.youtube.com/watch?v=short", "", None):
            with self.subTest(value), self.assertRaises(ValueError):
                yt.fetch(value)
        for bad in (0, -1, float("nan"), float("inf"), True, "1", None):
            with self.subTest(cap=bad), self.assertRaises(ValueError):
                yt.fetch(VIDEO, max_charge_usd=bad)
        for bad in ("english", "", ["en", 5]):
            with self.subTest(language=bad), self.assertRaises(ValueError):
                yt.fetch(VIDEO, bad)
        with self.assertRaises(ValueError):
            yt.fetch(VIDEO, timeout=5)
        self.nothing_sent()

    def test_error_row_is_raised(self):
        self.api.rows = [error_row("NO_CAPTIONS", VIDEO)]
        with self.assertRaises(yt.VideoError) as caught:
            yt.fetch(VIDEO)
        error = caught.exception
        self.assertEqual((error.code, error.video_id, error.temporary), ("NO_CAPTIONS", VIDEO, False))
        self.assertIn("The video has no captions.", str(error))
        self.assertTrue(yt.VideoError("BLOCKED", "x").temporary)

    def test_no_row_explains_the_limit(self):
        with self.assertRaisesRegex(yt.ApifyError, "max_charge_usd=0.001"):
            yt.fetch(VIDEO, max_charge_usd=0.001)

    def test_other_language_is_returned_with_a_warning(self):
        self.api.rows = [ok_row(language="fr", tracks=("fr", "en (auto)"))]
        with self.assertWarnsRegex(yt.TranscriptWarning, r"than de, es: jNQXAC9IVRw is fr, has fr, en \(auto\)"):
            self.assertEqual(yt.fetch(VIDEO, ["de", "es"]).language_code, "fr")

    def test_no_warning_for_a_regional_variant(self):
        self.api.rows = [ok_row(language="en-US")]
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            yt.fetch(VIDEO, "en")


class Problems(Case):
    def test_token_missing_or_broken(self):
        with mock.patch.dict(os.environ, {"APIFY_TOKEN": ""}), self.assertRaisesRegex(yt.ApifyError, "APIFY_TOKEN"):
            yt.fetch(VIDEO)
        with self.assertRaises(yt.ApifyError) as caught:
            yt.fetch(VIDEO, token="secret\nvalue")
        self.assertNotIn("secret", str(caught.exception))
        self.nothing_sent()

    def test_refused_calls(self):
        for status, words in ((401, "Check your Apify token"), (402, "not enough credit")):
            with self.subTest(status):
                self.api.fail_next = [("/runs", status, {"error": {"type": "x", "message": "API says no"}})]
                with self.assertRaises(yt.ApifyError) as caught:
                    yt.fetch(VIDEO)
                self.assertEqual(caught.exception.status, status)
                self.assertIn("API says no", str(caught.exception))
                self.assertIn(words, str(caught.exception))
                self.assertNotIn(TOKEN, str(caught.exception))

    def test_a_failed_start_is_never_repeated(self):
        self.api.fail_next = [("/runs", 502, b"<html>bad gateway</html>")]
        with self.assertRaisesRegex(yt.ApifyError, "A run may have started"):
            yt.fetch(VIDEO)
        self.assertEqual(len(self.api.requests), 1)

    def test_rate_limit_and_failed_reads_are_repeated(self):
        self.api.rows = [ok_row()]
        self.api.fail_next = [
            ("/actors/", 429, {"error": {"message": "slow down"}}),
            ("/actor-runs/", 500, b""),
            ("/datasets/", 503, b""),
            ("/datasets/", 200, b"cut off {"),
        ]
        self.assertEqual(yt.fetch(VIDEO).video_id, VIDEO)
        self.assertEqual(self.api.fail_next, [])
        self.assertEqual(len(self.api.sent("/actors/")), 2)

    def test_no_connection(self):
        with mock.patch.object(yt, "API_URL", "http://127.0.0.1:9"), self.assertRaisesRegex(
            yt.ApifyError, "Could not reach the Apify API"
        ):
            yt.fetch(VIDEO)

    def test_lost_results_say_where_they_are(self):
        self.api.fail_next = [("/datasets/", 403, {"error": {"message": "no"}})]
        with self.assertRaisesRegex(yt.ApifyError, "dataset data1"):
            yt.fetch(VIDEO)

    def test_run_that_failed_or_never_ends(self):
        self.api.statuses = ["FAILED"]
        with self.assertRaisesRegex(yt.ApifyError, "ended as FAILED: The message of the run"):
            yt.fetch(VIDEO)
        self.api.statuses = ["RUNNING"]
        with mock.patch.object(yt.time, "monotonic", side_effect=[0, 10, 1000]), self.assertRaisesRegex(
            yt.ApifyError, "still RUNNING"
        ):
            yt.fetch(VIDEO)

    def test_token_is_not_sent_to_another_host(self):
        other = FakeApify()
        self.addCleanup(other.close)
        other.rows = [ok_row()]
        target = f"{other.url}/datasets/data1/items?offset=0&limit=200".replace("127.0.0.1", "localhost")
        self.api.fail_next = [("/datasets/", 302, target.encode())]
        with mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1,localhost", "NO_PROXY": "127.0.0.1,localhost"}):
            yt.fetch(VIDEO)
        self.assertEqual([r["auth"] for r in other.requests], [None])


class FetchMany(Case):
    def test_order_errors_and_counts(self):
        channel = "https://www.youtube.com/@channel"
        self.api.rows = [ok_row("ccccccccccc", channel), error_row(), ok_row("bbbbbbbbbbb", channel), ok_row()]
        self.api.found = 4
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            batch = yt.fetch_many([VIDEO, link(VIDEO), f"youtu.be/{OTHER}", "youtube.com/@channel/videos"], 2)
        self.assertEqual(self.api.requests[0]["body"], {
            "urls": [link(VIDEO), link(OTHER), channel], "maxVideosPerChannel": 2})
        self.assertEqual([t.video_id for t in batch], [VIDEO, "ccccccccccc", "bbbbbbbbbbb"])
        self.assertEqual([e.code for e in batch.errors], ["NO_CAPTIONS"])
        self.assertEqual((len(batch), batch[0].video_id, batch.missing, batch.run_id), (3, VIDEO, 0, "run1"))
        self.assertEqual(batch.charged_events["transcript"], 4)

    def test_channel_and_playlist_links(self):
        for value, clean in (
            ("https://www.youtube.com/@name/videos", "https://www.youtube.com/@name"),
            ("https://www.youtube.com/playlist?list=PL_1-2&si=x", "https://www.youtube.com/playlist?list=PL_1-2"),
            ("youtube.com/channel/UC123", "https://www.youtube.com/channel/UC123"),
            ("youtube.com/c/Name", "https://www.youtube.com/c/Name"),
        ):
            with self.subTest(value):
                self.assertEqual(yt._parse_link(value), ("list", clean))

    def test_spending_limit_is_reported(self):
        self.api.rows, self.api.found = [ok_row()], 5
        with self.assertWarnsRegex(yt.TranscriptWarning, r"4 video\(s\) not transcribed.*max_charge_usd=0.05"):
            batch = yt.fetch_many("https://www.youtube.com/@channel")
        self.assertEqual((len(batch), batch.missing), (1, 4))

    def test_paid_rows_of_a_failed_run_are_kept(self):
        self.api.rows, self.api.statuses = [ok_row()], ["TIMED-OUT"]
        with self.assertWarnsRegex(yt.TranscriptWarning, "TIMED-OUT"):
            batch = yt.fetch_many([VIDEO, OTHER])
        self.assertEqual((len(batch), batch.missing), (1, None))

    def test_more_than_one_page_of_results(self):
        self.api.rows = [ok_row(f"{number:011d}", "https://www.youtube.com/@channel") for number in range(450)]
        self.assertEqual(len(yt.fetch_many("https://www.youtube.com/@channel", 450)), 450)
        self.assertEqual([r["query"]["offset"] for r in self.api.sent("/datasets/")], ["0", "200", "400"])

    def test_wrong_input_costs_nothing(self):
        for source, count in (([], 10), ([VIDEO, "nonsense"], 10), (VIDEO, 0), (VIDEO, 1001), (VIDEO, True)):
            with self.subTest(source=source, count=count), self.assertRaises(ValueError):
                yt.fetch_many(source, count)
        self.nothing_sent()


class CommandLine(Case):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = yt.main(list(args))
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def test_txt_json_srt(self):
        self.api.rows = [ok_row()]
        self.assertEqual(self.run_cli(VIDEO), (0, "Hello there. Žluťoučký kůň\n", ""))
        code, out, _ = self.run_cli(VIDEO, "--format", "json")
        self.assertEqual(json.loads(out)["snippets"][0], {"text": "Hello there.", "start": 1.2, "duration": 2.16})
        code, out, _ = self.run_cli(VIDEO, "--format", "srt", "--language", "en", "--max-charge-usd", "0.02")
        self.assertEqual(
            out,
            "1\n00:00:01,200 --> 00:00:03,360\nHello there.\n\n"
            "2\n01:01:01,500 --> 01:01:02,000\nŽluťoučký kůň\n\n",
        )
        start = self.api.sent("/actors/")[-1]
        self.assertEqual((start["query"]["maxTotalChargeUsd"], start["body"]["language"]), ("0.02", "en"))

    def test_several_videos(self):
        self.api.rows, self.api.found = [ok_row(), error_row()], 3
        code, out, err = self.run_cli(VIDEO, OTHER)
        self.assertEqual(code, 1)
        self.assertIn(f"# Title {VIDEO}\n{link(VIDEO)}\n\nHello there.", out)
        self.assertIn("Error: NO_CAPTIONS", err)
        self.assertIn("Warning: Run run1 ended early", err)
        self.assertEqual(len(json.loads(self.run_cli(VIDEO, OTHER, "--format", "json")[1])), 1)

    def test_empty_result_is_an_error(self):
        code, out, err = self.run_cli("https://www.youtube.com/@channel", "--format", "txt")
        self.assertEqual((code, out.strip()), (1, ""))
        self.assertIn("returned no transcript", err)

    def test_one_file_per_video(self):
        self.api.rows = [ok_row(), ok_row(OTHER)]
        with tempfile.TemporaryDirectory() as folder:
            code, out, _ = self.run_cli(VIDEO, OTHER, "--format", "srt", "--out-dir", folder)
            self.assertEqual(code, 0)
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), sorted([f"{VIDEO}.srt", f"{OTHER}.srt"]))
            self.assertIn("Žluťoučký kůň", (Path(folder) / f"{VIDEO}.srt").read_text(encoding="utf-8"))

    def test_mistakes_cost_nothing(self):
        code, _, err = self.run_cli("https://www.youtube.com/@channel", "--format", "srt")
        self.assertEqual(code, 2)
        self.assertIn("--out-dir", err)
        code, _, err = self.run_cli("https://example.com/")
        self.assertEqual(code, 1)
        self.assertIn("Error: Not a YouTube", err)
        self.nothing_sent()


class FreeFirst(unittest.TestCase):
    """examples/free_first.py with a stand-in for youtube-transcript-api."""

    def load(self, library):
        spec = importlib.util.spec_from_file_location("free_first", ROOT / "examples" / "free_first.py")
        example = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"youtube_transcript_api": library}):
            spec.loader.exec_module(example)
        example.fetch = mock.Mock(return_value="paid")
        return example

    def library(self, error_name=None):
        library = types.ModuleType("youtube_transcript_api")
        library.RequestBlocked = type("RequestBlocked", (Exception,), {})
        library.IpBlocked = type("IpBlocked", (library.RequestBlocked,), {})
        library.TranscriptsDisabled = type("TranscriptsDisabled", (Exception,), {})
        library.VideoUnavailable = type("VideoUnavailable", (Exception,), {})
        effect = {"side_effect": getattr(library, error_name)} if error_name else {"return_value": "free"}
        library.YouTubeTranscriptApi = mock.Mock(return_value=mock.Mock(fetch=mock.Mock(**effect)))
        return library

    def test_free_result_starts_no_run(self):
        example = self.load(self.library())
        self.assertEqual(example.get_transcript(VIDEO), "free")
        example.fetch.assert_not_called()

    def test_blocked_uses_the_paid_run(self):
        for name in ("RequestBlocked", "IpBlocked", "TranscriptsDisabled"):
            with self.subTest(name):
                example = self.load(self.library(name))
                self.assertEqual(example.get_transcript(VIDEO, ["de"]), "paid")
                example.fetch.assert_called_once_with(VIDEO, languages=["de"])

    def test_other_errors_are_not_paid_for(self):
        library = self.library("VideoUnavailable")
        example = self.load(library)
        with self.assertRaises(library.VideoUnavailable):
            example.get_transcript(VIDEO)
        example.fetch.assert_not_called()

    def test_library_not_installed(self):
        self.assertEqual(self.load(None).get_transcript(VIDEO), "paid")


class Files(unittest.TestCase):
    def test_python_code_in_the_readme_is_valid(self):
        blocks = re.findall(r"```python\n(.*?)```", (ROOT / "README.md").read_text(encoding="utf-8"), re.S)
        self.assertTrue(blocks)
        for block in blocks:
            compile(block, "README.md", "exec")

    def test_n8n_files_hold_no_secrets(self):
        files = sorted((ROOT / "n8n").glob("*.json"))
        self.assertEqual(len(files), 3)
        for path in files:
            with self.subTest(path.name):
                text = path.read_text(encoding="utf-8")
                nodes = json.loads(text)["nodes"]
                self.assertFalse([node["name"] for node in nodes if "credentials" in node])
                self.assertEqual(set(re.findall(r"[\w.+-]+@[\w-]+\.\w+", text)) - {"you@example.com"}, set())
                self.assertIsNone(re.search(r"apify_api_\w+|\d{8,10}:[\w-]{30,}|spreadsheets/d/|[?&]token=", text))


if __name__ == "__main__":
    unittest.main()
