# youtube-transcript-on-server

Your YouTube transcript code works on your laptop, but on a server it stops with this?

```text
youtube_transcript_api._errors.RequestBlocked:
Could not retrieve a transcript for the video https://www.youtube.com/watch?v=...! This is most likely caused by:

YouTube is blocking requests from your IP.
```

Or with `IpBlocked`? Or with `TranscriptsDisabled`, for a video that clearly has captions?

Your code is probably fine. YouTube blocks many IP addresses of cloud providers such as AWS, Google Cloud, Azure, Heroku and DigitalOcean.

**The fix:** keep using the free library, and only when it is blocked, get the captions through a paid hosted service with residential IP addresses. You pay a small amount per transcript through your own Apify account, which has a free plan with monthly credit. This small Python module does the second part.

```python
from youtube_transcript_api import RequestBlocked, TranscriptsDisabled, YouTubeTranscriptApi
from youtube_transcript_on_server import fetch


def get_transcript(video_id, languages=("en",)):
    try:
        return YouTubeTranscriptApi().fetch(video_id, languages=languages)  # free
    except (RequestBlocked, TranscriptsDisabled):  # IpBlocked is a kind of RequestBlocked
        return fetch(video_id, languages=languages)  # paid, see "What it costs"
```

Both calls return snippets with `text`, `start` and `duration`, so the code that reads them stays the same. The few differences are [listed below](#what-is-different-from-youtube-transcript-api).

**Who is behind this:** Aemon wrote this module and also builds the [YouTube Transcript Scraper](https://apify.com/aemon/youtube-transcript-scraper) Actor that it calls. An Actor is a program that runs on the Apify platform. This one is a paid service, and we earn money when you use it.

**When you don't need this:**

- Your code runs at home or in an office and is not blocked. Use [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api) alone. It is free and very good.
- You have your own residential proxies. youtube-transcript-api can use them: see [Working around IP bans](https://github.com/jdepoix/youtube-transcript-api#working-around-ip-bans-requestblocked-or-ipblocked-exception) in its README.

## Install

```bash
pip install git+https://github.com/aemon-cz/youtube-transcript-on-server
```

No git on the machine, for example in a slim Docker image? Use the ZIP file:

```bash
pip install https://github.com/aemon-cz/youtube-transcript-on-server/archive/refs/heads/main.zip
```

It needs Python 3.9 or newer and no other packages. It is one file, so you can also copy `youtube_transcript_on_server.py` into your project.

Then set your Apify API token. You find it in Apify Console, under **Settings > API & Integrations**. Apify has a free plan with some credit every month.

```bash
export APIFY_TOKEN=your_token        # Linux, macOS
$env:APIFY_TOKEN = "your_token"      # Windows PowerShell
```

## Use

### One video

```python
from youtube_transcript_on_server import fetch

transcript = fetch("https://www.youtube.com/watch?v=jNQXAC9IVRw")  # a video ID works too

for snippet in transcript:
    print(snippet.start, snippet.duration, snippet.text)

print(transcript.title, transcript.language_code, transcript.is_generated)
print(transcript.text)            # everything as one string
print(transcript.to_raw_data())   # a list of dicts with text, start and duration
```

### Many videos, a channel or a playlist

```python
from youtube_transcript_on_server import fetch_many

batch = fetch_many("https://www.youtube.com/@3blue1brown", max_videos=5)

for transcript in batch:
    print(transcript.title, len(transcript))

for error in batch.errors:        # videos that could not be read
    print(error.code, error.url)
```

`fetch_many` also takes a list of video links and IDs. It does everything in one run, so for a list it is faster than calling `fetch` in a loop. `max_videos` counts for each channel or playlist. It does not shorten a list of videos. A link with both `v=` and `list=` counts as one video; for the playlist use `youtube.com/playlist?list=...`.

### Command line

```bash
python -m youtube_transcript_on_server VIDEO --format txt
python -m youtube_transcript_on_server VIDEO --format srt --out-dir subtitles
python -m youtube_transcript_on_server CHANNEL_OR_PLAYLIST --max-videos 5 --format json --out-dir transcripts
```

The formats are `txt`, `json` and `srt`. With `--out-dir` you get one file per video, named after the video ID; without it, the text is printed. `--help` shows all options.

### Free library first

The example at the top is also a file, [`examples/free_first.py`](examples/free_first.py). pip does not install it, so download it first, then run it with a video ID:

```bash
pip install youtube-transcript-api
python examples/free_first.py jNQXAC9IVRw
```

It works without youtube-transcript-api too, but then every call is a paid run.

It also catches `TranscriptsDisabled`, because a blocked server sometimes gets this error for a video that has captions. If the video really has none, the paid call says `NO_CAPTIONS`, and you pay only the small fee for starting a run.

## What it costs

You pay Apify for each transcript, the same for a short and a long video, plus a very small fee for each run. The residential proxies are included. Videos without captions, private videos and videos that fail are not charged. The current prices are on the [Actor's pricing page](https://apify.com/aemon/youtube-transcript-scraper/pricing).

**Every call has a spending limit.** It is `max_charge_usd`, and the default is low: `0.05` US dollars per run. Apify never charges a run more than its limit. That is enough for about 20 videos (prices of December 2026). The limit is for one call, not for all calls together: a loop over 1,000 videos starts 1,000 paid runs. For a longer list in one call, raise it yourself:

```python
batch = fetch_many(my_videos, max_charge_usd=1.00)
```

If the limit stops a run early, you get the transcripts that were finished, `batch.missing` says how many videos are left (`None` if that is not known), and Python shows a `TranscriptWarning`. When you run the same list again, the finished videos are charged again, so send only the ones you still need.

## Errors

| You get | What it means |
| --- | --- |
| `VideoError` with `code` `NO_CAPTIONS` | The video has no captions. |
| `PRIVATE`, `UNAVAILABLE` | The video is private, removed or does not exist. |
| `AGE_RESTRICTED`, `MEMBERS_ONLY`, `LOGIN_REQUIRED` | YouTube shows the video only to people who are signed in or who pay. |
| `LIVE_NOT_SUPPORTED` | The live stream is still running, or the premiere has not started. |
| `CHANNEL_NOT_FOUND`, `PLAYLIST_NOT_FOUND` | The link leads nowhere, or the playlist is empty or private. |
| `UNSUPPORTED_URL` | The link is not a valid video, channel or playlist link. |
| `BLOCKED`, `NETWORK` | A temporary problem. The Actor already tried again from new IP addresses. `error.temporary` is `True`: try later. |
| `ApifyError` | The run itself did not work: wrong token, no credit left, no connection. |
| `ValueError` | Wrong input. Nothing was sent and nothing was charged. |

`fetch` raises these errors. `fetch_many` puts each `VideoError` into `batch.errors` and goes on with the other videos.

## What is different from youtube-transcript-api

- **Language:** only the first code in `languages` is sent. If the video has no captions in it, you get the captions in the language spoken in the video and a `TranscriptWarning`, not `NoTranscriptFound`. You pay for that transcript too. Check `transcript.language_code` when the language matters. Without `languages` you get the spoken language, while youtube-transcript-api asks for English.
- `transcript.language` holds the code (`en`), not the name (`English`).
- `duration` is cut where the next snippet starts, so snippets do not overlap. Line breaks inside a snippet are replaced by spaces, and times are rounded to 0.01 s.
- There is no `list()`, no `translate()` and no `preserve_formatting`.
- A call takes some seconds, because a run has to start. Our live test with one short video took about five seconds.

## What this is not

- Not speech to text. It reads the captions that YouTube already has, written or automatic.
- Not a way into private, members-only or age-restricted videos. It never signs in to YouTube.
- Not self-hosted. The code here is only the client. The work happens in the Actor on Apify, which is not part of this repository. The video links you send and the results are stored in your own Apify account.
- Not an official project of YouTube, Apify or the authors of youtube-transcript-api.

You are responsible for how you use the transcripts, including copyright and YouTube's terms.

## n8n workflows

The folder [`n8n/`](n8n/) has three free workflows that you can import: TikTok hooks to Google Sheets, podcast show notes by email, and a Telegram bot that turns a video link into a transcript. They call two other Actors by Aemon.

## Tests

```bash
python -m unittest discover -s tests
```

The tests need no token and no internet, and they cost nothing.

Something does not work? Open an issue here, and never paste your Apify token into it.

License: [MIT](LICENSE)
