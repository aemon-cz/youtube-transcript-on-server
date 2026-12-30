"""YouTube transcripts for code that runs on a server whose IP address YouTube blocks.

fetch(video) and fetch_many(videos, channel or playlist) start the hosted Apify Actor
aemon/youtube-transcript-scraper on your own Apify account, wait for it and return the captions in the
shape that youtube-transcript-api uses. Every call is a paid run with a spending limit.

Command line: python -m youtube_transcript_on_server VIDEO [--format txt|json|srt]
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple, Union

__version__ = "0.1.0"
__all__ = [
    "ApifyError",
    "FetchedTranscript",
    "FetchedTranscriptSnippet",
    "TranscriptBatch",
    "TranscriptError",
    "TranscriptWarning",
    "VideoError",
    "fetch",
    "fetch_many",
    "to_srt",
]

API_URL = "https://api.apify.com/v2"
ACTOR = "aemon~youtube-transcript-scraper"
DEFAULT_MAX_CHARGE_USD = 0.05

_PAGE_SIZE = 200
_MAYBE_STARTED = " A run may have started: check Apify Console before you try again."
_UNFINISHED = ("READY", "RUNNING", "TIMING-OUT", "ABORTING")
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_LANGUAGE = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,4})?")


# ---------------------------------------------------------------- errors


class TranscriptError(Exception):
    """Base class of the errors raised here."""


class ApifyError(TranscriptError):
    """The Apify API refused the call, or the run gave no result. status is the HTTP status, if there was one."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class VideoError(TranscriptError):
    """One video or link could not be read. code is the Actor's errorCode, for example NO_CAPTIONS or PRIVATE."""

    def __init__(self, code: str, message: str, url: str = "", video_id: Optional[str] = None):
        super().__init__(f"{code}: {message} ({url})" if url else f"{code}: {message}")
        self.code = code
        self.url = url
        self.video_id = video_id
        self._args = (code, message, url, video_id)

    def __reduce__(self):  # so that it survives multiprocessing
        return type(self), self._args

    @property
    def temporary(self) -> bool:
        """True when trying again later can help."""
        return self.code in ("BLOCKED", "NETWORK")


class TranscriptWarning(UserWarning):
    """The result is usable but not exactly what was asked for: another language, or fewer videos."""


# ---------------------------------------------------------------- results


@dataclass
class FetchedTranscriptSnippet:
    text: str
    start: float
    duration: float


@dataclass
class FetchedTranscript:
    """Same fields and methods as the fetched transcript of youtube-transcript-api, plus a few details."""

    snippets: List[FetchedTranscriptSnippet]
    video_id: str
    language: str  # the language code again: the Actor does not return the language's name
    language_code: str
    is_generated: bool
    title: Optional[str] = None
    channel: Optional[str] = None
    url: Optional[str] = None
    available_languages: List[str] = field(default_factory=list)
    row: Dict[str, Any] = field(default_factory=dict, repr=False)  # everything the Actor returned

    def __iter__(self) -> Iterator[FetchedTranscriptSnippet]:
        return iter(self.snippets)

    def __getitem__(self, index):
        return self.snippets[index]

    def __len__(self) -> int:
        return len(self.snippets)

    def to_raw_data(self) -> List[Dict[str, Any]]:
        return [asdict(snippet) for snippet in self.snippets]

    @property
    def text(self) -> str:
        return " ".join(snippet.text for snippet in self.snippets)


@dataclass
class TranscriptBatch:
    """Result of fetch_many. Iterating over it gives the transcripts."""

    transcripts: List[FetchedTranscript]
    errors: List[VideoError]
    missing: Optional[int]  # videos found but not reached (spending limit or timeout); None = not known
    run_id: str
    charged_events: Dict[str, int]  # what Apify counted when the run ended, for example {"transcript": 3}

    def __iter__(self) -> Iterator[FetchedTranscript]:
        return iter(self.transcripts)

    def __getitem__(self, index):
        return self.transcripts[index]

    def __len__(self) -> int:
        return len(self.transcripts)


# ---------------------------------------------------------------- public functions


def fetch(
    video: str,
    languages: Union[str, Iterable[str], None] = None,
    *,
    max_charge_usd: float = DEFAULT_MAX_CHARGE_USD,
    timeout: int = 300,
    token: Optional[str] = None,
) -> FetchedTranscript:
    """Transcript of one video, given as a video ID or a link.

    languages: only the FIRST code is sent, as the preferred caption language. A video without it comes
        back in the language spoken in it, with a TranscriptWarning. None = the spoken language.
    max_charge_usd: the most this run may cost. timeout: seconds the run may take.
    token: your Apify API token; by default the environment variable APIFY_TOKEN.

    Raises VideoError when the video has no readable captions and ApifyError when the run itself fails.
    """
    kind, link = _parse_link(video)
    if kind != "video":
        raise ValueError(f"fetch() takes one video. Use fetch_many() for a channel or playlist: {video}")
    batch = _transcribe([link], 1, languages, max_charge_usd, timeout, token)
    if batch.errors:
        raise batch.errors[0]
    if not batch.transcripts:
        raise ApifyError(
            f"Run {batch.run_id} returned no transcript. The spending limit "
            f"(max_charge_usd={max_charge_usd}) may be lower than the price of one video."
        )
    return batch.transcripts[0]


def fetch_many(
    source: Union[str, Iterable[str]],
    max_videos: int = 10,
    languages: Union[str, Iterable[str], None] = None,
    *,
    max_charge_usd: float = DEFAULT_MAX_CHARGE_USD,
    timeout: int = 900,
    token: Optional[str] = None,
) -> TranscriptBatch:
    """Transcripts of a channel link, a playlist link, or a list of video IDs and links, in one run.

    max_videos: how many videos to take from EACH channel or playlist (1 to 1000). It does not shorten a
        list of videos. The other arguments are those of fetch().

    A video that cannot be read does not stop the others: it is in .errors. When the spending limit or the
    timeout ends the run early you get what was finished, and a TranscriptWarning.
    """
    if isinstance(max_videos, bool) or not isinstance(max_videos, int) or not 1 <= max_videos <= 1000:
        raise ValueError("max_videos must be a whole number from 1 to 1000.")
    sources = [source] if isinstance(source, str) else list(source)
    if not sources:
        raise ValueError("Give at least one video, channel or playlist.")
    links = list(dict.fromkeys(_parse_link(item)[1] for item in sources))
    return _transcribe(links, max_videos, languages, max_charge_usd, timeout, token)


def to_srt(transcript: Iterable[FetchedTranscriptSnippet]) -> str:
    """The snippets as an SRT subtitle file."""
    return "\n".join(
        f"{number}\n{_srt_time(s.start)} --> {_srt_time(s.start + s.duration)}\n{s.text}\n"
        for number, s in enumerate(transcript, 1)
    )


# ---------------------------------------------------------------- input


def _parse_link(value: str) -> Tuple[str, str]:
    """("video" | "list", clean link). Raises ValueError before anything is sent or paid."""
    raw = value.strip() if isinstance(value, str) else ""
    if _VIDEO_ID.fullmatch(raw):
        return "video", f"https://www.youtube.com/watch?v={raw}"
    url = urllib.parse.urlsplit(raw if re.match(r"https?://", raw, re.I) else f"https://{raw}")
    host = (url.hostname or "").lower()
    parts = [part for part in url.path.split("/") if part]
    query = urllib.parse.parse_qs(url.query)
    first, second = (parts + ["", ""])[:2]

    video_id = None
    if host == "youtu.be":
        video_id = first
    elif re.fullmatch(r"([a-z0-9-]+\.)?(youtube|youtube-nocookie)\.com", host):
        if first == "watch":
            video_id = query.get("v", [""])[0]
        elif first in ("shorts", "live", "embed", "v", "e"):
            video_id = second
        elif first == "playlist" and query.get("list"):
            return "list", "https://www.youtube.com/playlist?list=" + urllib.parse.quote(query["list"][0], safe="")
        elif first.startswith("@") and len(first) > 1:
            return "list", f"https://www.youtube.com/{first}"
        elif first in ("channel", "c", "user") and second:
            return "list", f"https://www.youtube.com/{first}/{second}"
    if video_id and _VIDEO_ID.fullmatch(video_id):
        return "video", f"https://www.youtube.com/watch?v={video_id}"
    raise ValueError(f"Not a YouTube video ID or a video, channel or playlist link: {value!r}")


def _language_codes(languages: Union[str, Iterable[str], None]) -> List[str]:
    codes = [] if languages is None else [languages] if isinstance(languages, str) else list(languages)
    for code in codes:
        if not isinstance(code, str) or not _LANGUAGE.fullmatch(code):
            raise ValueError(f"Not a language code such as en, es or pt-BR: {code!r}")
    return codes


def _speaks(transcript: FetchedTranscript, codes: List[str]) -> bool:
    got = transcript.language_code.lower()
    return any(got == code.lower() or got.split("-")[0] == code.lower() for code in codes)


def _read_token(token: Optional[str]) -> str:
    token = (token if token is not None else os.environ.get("APIFY_TOKEN", "")).strip()
    if not token:
        raise ApifyError("No Apify token. Set the environment variable APIFY_TOKEN or pass token=...")
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        # http.client would print the whole header in its own error, so stop here without showing it.
        raise ApifyError("The Apify token contains spaces or other characters that do not belong there.")
    return token


# ---------------------------------------------------------------- the run


def _transcribe(links, max_videos, languages, max_charge_usd, timeout, token) -> TranscriptBatch:
    codes = _language_codes(languages)
    if isinstance(max_charge_usd, bool) or not isinstance(max_charge_usd, (int, float)) or not (
        math.isfinite(max_charge_usd) and max_charge_usd > 0
    ):
        raise ValueError("max_charge_usd must be a number above 0.")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 30:
        raise ValueError("timeout must be a whole number of seconds, 30 or more.")
    token = _read_token(token)

    run_input: Dict[str, Any] = {"urls": links, "maxVideosPerChannel": max_videos}
    if codes:
        run_input["language"] = codes[0]
    query = {"timeout": timeout, "maxTotalChargeUsd": max_charge_usd}
    run = _call("POST", f"/actors/{ACTOR}/runs", token, query, run_input)["data"]
    run_id = run["id"]

    # The run ends by itself at its timeout; the extra time covers waiting for a free slot at Apify.
    deadline = time.monotonic() + timeout + 120
    while run["status"] in _UNFINISHED:
        if time.monotonic() > deadline:
            raise ApifyError(f"Run {run_id} is still {run['status']}. Its results will be in Apify Console.")
        time.sleep(1)
        run = _call("GET", f"/actor-runs/{run_id}", token, {"waitForFinish": 60})["data"]

    try:
        rows = _read_rows(run["defaultDatasetId"], token)
    except ApifyError as error:
        raise ApifyError(
            f"Run {run_id} finished, but its results could not be downloaded: {error} "
            f"They are in dataset {run['defaultDatasetId']} in Apify Console; a new run is charged again.",
            error.status,
        ) from None

    status = run["status"]
    if status != "SUCCEEDED" and not rows:
        raise ApifyError(f"Run {run_id} ended as {status}: {run.get('statusMessage') or 'no message'}")

    # Rows are saved in the order the videos finish, so put them back in the order of the input.
    order = {link: position for position, link in enumerate(links)}
    rows.sort(key=lambda row: order.get(row.get("inputUrl"), len(order)))
    good = [_transcript(row) for row in rows if row.get("status") == "ok"]
    bad = [_video_error(row) for row in rows if row.get("status") != "ok"]

    missing = _count_missing(run, rows, token)
    if missing or status != "SUCCEEDED":
        how_many = f"{missing} video(s)" if missing else "some videos"
        warnings.warn(
            f"Run {run_id} ended early ({status}): {how_many} not transcribed. The usual reasons are the "
            f"spending limit (max_charge_usd={max_charge_usd}) and the timeout ({timeout} s).",
            TranscriptWarning,
            stacklevel=3,
        )
    other = [t for t in good if codes and not _speaks(t, codes)]
    if other:
        examples = "; ".join(
            f"{t.video_id} is {t.language_code}, has {', '.join(t.available_languages) or 'nothing else'}"
            for t in other[:5]
        )
        warnings.warn(
            f"{len(other)} video(s) came back in another language than {', '.join(codes)}: {examples}",
            TranscriptWarning,
            stacklevel=3,
        )
    charged = {event: count for event, count in (run.get("chargedEventCounts") or {}).items() if count}
    return TranscriptBatch(good, bad, missing, run_id, charged)


def _read_rows(dataset_id: str, token: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    while True:
        query = {"format": "json", "offset": len(rows), "limit": _PAGE_SIZE}
        page = _call("GET", f"/datasets/{dataset_id}/items", token, query)
        rows.extend(page)
        if len(page) < _PAGE_SIZE:
            return rows


def _count_missing(run: Dict[str, Any], rows: List[Dict[str, Any]], token: str) -> Optional[int]:
    """The Actor ends as SUCCEEDED when it stops at the spending limit; its STATS record shows the difference."""
    try:
        stats = _call("GET", f"/key-value-stores/{run['defaultKeyValueStoreId']}/records/STATS", token)
        found = int(stats["videos"])
    except (ApifyError, KeyError, TypeError, ValueError):
        return None  # never lose a finished result over a counter
    return max(0, found - len({row["videoId"] for row in rows if row.get("videoId")}))


def _transcript(row: Dict[str, Any]) -> FetchedTranscript:
    snippets = [
        FetchedTranscriptSnippet(s["text"], s["start"], round(max(0.0, s["end"] - s["start"]), 3))
        for s in row.get("segments") or []
    ]
    code = row.get("language") or ""
    return FetchedTranscript(
        snippets=snippets,
        video_id=row["videoId"],
        language=code,
        language_code=code,
        is_generated=row.get("captionType") == "auto",
        title=row.get("title"),
        channel=row.get("channel"),
        url=row.get("url"),
        available_languages=list(row.get("captionLanguages") or []),
        row=row,
    )


def _video_error(row: Dict[str, Any]) -> VideoError:
    return VideoError(
        row.get("errorCode") or "FAILED",
        row.get("error") or "Unknown error.",
        row.get("url") or row.get("inputUrl") or "",
        row.get("videoId"),
    )


# ---------------------------------------------------------------- HTTP


def _call(method: str, path: str, token: str, query: Optional[dict] = None, body: Any = None) -> Any:
    url = API_URL + path + (f"?{urllib.parse.urlencode(query)}" if query else "")
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        method=method,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": f"youtube-transcript-on-server/{__version__}",
        },
    )
    # "Unredirected": urllib must not hand the token to another host if the API ever redirects.
    request.add_unredirected_header("Authorization", f"Bearer {token}")

    for wait in (1, 3, 9, None):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            # 429 = refused, nothing started. After any other failed POST a run may exist, so a second try could be
            # charged twice: only reading is repeated.
            retry = error.code == 429 or (error.code >= 500 and method == "GET")
            if not retry or wait is None:
                raise _api_error(error, _MAYBE_STARTED if method == "POST" and error.code >= 500 else "") from None
        except (OSError, http.client.HTTPException, ValueError) as error:
            if method != "GET" or wait is None:
                reason = getattr(error, "reason", None) or error
                hint = _MAYBE_STARTED if method == "POST" else ""
                raise ApifyError(f"Could not reach the Apify API: {reason}.{hint}") from None
        time.sleep(wait)


def _api_error(error: urllib.error.HTTPError, hint: str = "") -> ApifyError:
    try:
        message = json.loads(error.read().decode("utf-8"))["error"]["message"]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        message = error.reason
    if error.code == 401:
        hint = " Check your Apify token."
    elif error.code == 402:
        hint = " Your Apify account has not enough credit left, or it reached a limit of its plan."
    return ApifyError(f"Apify API answered HTTP {error.code}: {message}{hint}", error.code)


# ---------------------------------------------------------------- command line


def _srt_time(seconds: float) -> str:
    total = max(0, round(seconds * 1000))
    return f"{total // 3600000:02}:{total // 60000 % 60:02}:{total // 1000 % 60:02},{total % 1000:03}"


def _as_dict(t: FetchedTranscript) -> Dict[str, Any]:
    return {
        "video_id": t.video_id,
        "url": t.url,
        "title": t.title,
        "channel": t.channel,
        "language_code": t.language_code,
        "is_generated": t.is_generated,
        "snippets": t.to_raw_data(),
    }


def _render(t: FetchedTranscript, form: str) -> str:
    if form == "json":
        return json.dumps(_as_dict(t), ensure_ascii=False, indent=2)
    return to_srt(t) if form == "srt" else t.text


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m youtube_transcript_on_server",
        description="YouTube transcripts through the Apify Actor aemon/youtube-transcript-scraper. "
        "Every call is a paid run on your Apify account. Needs the environment variable APIFY_TOKEN.",
        epilog="Put -- before a video ID that starts with a dash.",
    )
    parser.add_argument("source", nargs="+", help="video ID, or a link to a video, channel or playlist")
    parser.add_argument("--format", choices=("txt", "json", "srt"), default="txt")
    parser.add_argument("--language", help="preferred caption language, for example en or pt-BR")
    parser.add_argument("--max-videos", type=int, default=10, help="videos per channel or playlist (default 10)")
    parser.add_argument(
        "--max-charge-usd",
        type=float,
        default=DEFAULT_MAX_CHARGE_USD,
        help=f"the most the run may cost, in US dollars (default {DEFAULT_MAX_CHARGE_USD})",
    )
    parser.add_argument("--out-dir", type=Path, help="write one file per video here instead of printing")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        single = len(args.source) == 1 and _parse_link(args.source[0])[0] == "video"
        if args.format == "srt" and not single and not args.out_dir:
            parser.error("several videos do not fit into one SRT file: add --out-dir")
        if args.out_dir:
            args.out_dir.mkdir(parents=True, exist_ok=True)  # before the run, so a bad path costs nothing
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            batch = fetch_many(args.source, args.max_videos, args.language, max_charge_usd=args.max_charge_usd)
    except (TranscriptError, ValueError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    if args.out_dir:
        for t in batch:
            path = args.out_dir / f"{t.video_id}.{args.format}"
            path.write_text(_render(t, args.format) + "\n", encoding="utf-8")
            print(path)
    elif single:
        for t in batch:
            print(_render(t, args.format))
    elif args.format == "json":
        print(json.dumps([_as_dict(t) for t in batch], ensure_ascii=False, indent=2))
    else:
        print("\n\n".join(f"# {t.title}\n{t.url}\n\n{t.text}" for t in batch))

    for warning in caught:
        print(f"Warning: {warning.message}", file=sys.stderr)
    for error in batch.errors:
        print(f"Error: {error}", file=sys.stderr)
    if not batch.transcripts and not batch.errors:
        print(f"Error: run {batch.run_id} returned no transcript.", file=sys.stderr)
    return 0 if batch.transcripts and not batch.errors else 1


if __name__ == "__main__":
    sys.exit(main())
