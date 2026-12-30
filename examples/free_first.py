"""Free library first, a paid run only when YouTube blocks this machine."""

import sys

from youtube_transcript_on_server import fetch

try:
    from youtube_transcript_api import RequestBlocked, TranscriptsDisabled, YouTubeTranscriptApi
except ImportError:
    YouTubeTranscriptApi = None  # not installed: every call below is a paid run


def get_transcript(video_id, languages=("en",)):
    if YouTubeTranscriptApi:
        try:
            return YouTubeTranscriptApi().fetch(video_id, languages=languages)
        except (RequestBlocked, TranscriptsDisabled):  # IpBlocked is a kind of RequestBlocked
            pass
    return fetch(video_id, languages=languages)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for snippet in get_transcript(sys.argv[1]):
        print(f"{snippet.start:8.2f}  {snippet.text}")
