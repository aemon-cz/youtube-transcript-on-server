# Three n8n workflows

Each file is one workflow for [n8n](https://n8n.io). They need no community nodes. No token, password or private address is in the files.

**Who is behind this:** Aemon made the workflows and also builds the two Apify Actors they call. The workflows are free. The Actors are paid services, and we earn money when you use them.

| File | What it does | What you connect |
| --- | --- | --- |
| [`tiktok-competitor-hooks-to-google-sheets.json`](tiktok-competitor-hooks-to-google-sheets.json) | Every Monday at 8:00 it takes the videos of the last 7 days from the TikTok profiles you list. It writes one row per video to Google Sheets: hook, summary, call to action, views and more. | Apify, Google Sheets |
| [`podcast-episodes-to-ai-show-notes-email.json`](podcast-episodes-to-ai-show-notes-email.json) | Every day at 7:00 it looks for new episodes of the podcasts you list. It sends one email per episode with a summary, key points, chapters and quotes. | Apify, Gmail |
| [`telegram-bot-video-link-to-transcript.json`](telegram-bot-video-link-to-transcript.json) | You send your Telegram bot a link to a video, for example on TikTok or YouTube. It answers with a summary, the hook and the transcript. | Apify, a Telegram bot |

## Set up

1. In n8n, make a new workflow and choose **Import JSON** (older versions: **Import from File**) in the three-dot menu. Or copy the text of the file and paste it into the empty workflow.
2. Copy your API token from Apify Console, **Settings > API & Integrations**.
3. Open the HTTP Request node (its name starts with **Transcribe &**) and create a **Header Auth** credential. Name: `Authorization`. Value: `Bearer YOUR_APIFY_TOKEN`. Do not put the token into the URL.
4. Connect the other account from the table.
5. Change the example values, then test the workflow before you activate it:
   - **TikTok:** put your profiles into the **Settings** node, one link per line. In your sheet, first create the header row that the **Overview** note in the workflow lists. In the Google Sheets node, check that **Mapping Column Mode** is *Map Automatically* and that **Column to match on** is `videoId`.
   - **Podcasts:** put your podcast links and your email address into the **Settings** node. A manual test looks only at the last 24 hours, so on a day without a new episode it sends nothing. n8n does not save what a test run sent, so the first scheduled run transcribes and bills those episodes again.
   - **Telegram:** create a bot with BotFather in Telegram and add its token to both Telegram nodes. Your n8n must be reachable from the internet. The bot answers everybody who finds it, and you pay for each video, so keep its name to yourself.

## What it costs

You pay Apify for the videos and the minutes of audio that are transcribed, also when you test. The AI summary and the on-screen text cost extra. Failed videos and episodes are not charged, except the small start fee of each run: the podcast workflow starts one run per try of an episode. The podcast workflow remembers the episodes it sent and does not transcribe them again, and an email that failed is sent on the next run without a new transcript. An episode can be billed twice when a run is cut off, or when two runs overlap: keep runs an hour or more apart, and do not run it by hand while a scheduled run is going. When the AI summary fails, you get the transcript without notes. Current prices: [Video to Text](https://apify.com/aemon/video-to-text-for-ai/pricing) (TikTok and Telegram workflows) and [Podcast to Text](https://apify.com/aemon/podcast-audio-to-text/pricing) (podcast workflow).

The files set no spending limit. To add one, open the HTTP Request node and add the query parameter `maxTotalChargeUsd` with the most that one run may cost, in US dollars.

One request waits up to 5 minutes. In the TikTok and Telegram workflows, a run that takes longer gives you no result, but you still pay for what was finished, so keep the lists short. The podcast workflow sends one request per episode and tries a failed one again on the next runs.
