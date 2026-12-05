# brand-mention-monitor

An hourly brand mention monitor that needs no paid tool. It checks Google News and Hacker News for your terms, remembers what it has already seen, tags each new mention negative, neutral or positive, and sends the new ones to Telegram (and Slack if you want). Runs on GitHub Actions for free.

[![Tests](https://github.com/Nikkk2312/brand-mention-monitor/actions/workflows/tests.yml/badge.svg)](https://github.com/Nikkk2312/brand-mention-monitor/actions/workflows/tests.yml)

![Real output of the demo command, on fictional sample data](docs/demo-output.png)

Built by [Niket Jain](https://niketjain.pages.dev). MIT licence. The sample config and the saved replies are about a fictional brand, Kestrel Systems.

## The problem

Paid listening tools start at a few hundred dollars a month, and most small marketing teams need five percent of what they do.
They need one thing: tell me when someone writes about us, and shout if it is bad.

## What it does

- Searches free public sources every hour: Google News RSS and the Hacker News Algolia API. The Reddit search is still in the code, but Reddit closed its public feeds in November 2026, so that source is switched off (see Limits).
- Keeps only mentions that contain one of your include terms and none of your exclude terms, so "Kestrel Systems" does not drown in birdwatching.
- Dedupes with `state/seen.json`, which the GitHub Actions job commits back to the repo. A mention is sent once.
- Classifies each mention with keyword lists you own. Negative words win. An optional LLM pass (Claude or Gemini, behind a flag and an environment key) can refine the verdict.
- Sends one message per run with the new mentions, negatives first, with a separate ALERT line when any are negative. A quiet hour means no message: nothing new, nothing sent.
- Holds alerts during quiet hours (for example 23:00 to 07:00) and sends them, with their links, with the next run outside the window.
- If an alert cannot be sent, the mentions are held, the run fails so you can see it, and the next run tries again.

## Quick start

You need git and Python 3.10 or newer. On macOS or Linux type `python3` if `python` is not found.

```
git clone https://github.com/Nikkk2312/brand-mention-monitor.git
cd brand-mention-monitor
python -m pip install -r requirements.txt
python -m pytest -q
python -m monitor demo
```

If pip answers `externally-managed-environment` (recent Ubuntu, Debian and Homebrew Python do), run `python3 -m venv .venv` and `source .venv/bin/activate` first, then repeat the pip line.

The tests end with `127 passed`. The demo runs the whole pipeline on saved replies. It needs no network and sends nothing. This is the alert it prints (the full output is in [examples/demo-output.txt](examples/demo-output.txt)):

```
6 new mentions of Kestrel Systems, Kestrel Fleet
ALERT: 2 negative (matched: cancelled, outage)

[NEGATIVE] Reddit r/smallbusiness: Got overcharged by Kestrel Fleet after cancelling
https://www.reddit.com/r/smallbusiness/comments/sample2/overcharged_by_kestrel_fleet/
[NEGATIVE] Google News, Logistics Today (fictional): Customers report outage at Kestrel Systems after weekend update
https://news.example/logistics-today/kestrel-outage
[POSITIVE] Reddit r/fleetmanagement: Anyone using Kestrel Systems for inspection scheduling?
https://www.reddit.com/r/fleetmanagement/comments/sample1/anyone_using_kestrel_systems/
[POSITIVE] Hacker News comment: Ask HN: What do small logistics companies use for maintenance?
https://news.ycombinator.com/item?id=990000002
[NEUTRAL] Google News, Fleet Weekly (fictional): Kestrel Systems launches predictive maintenance for mid size fleets
https://news.example/fleet-weekly/kestrel-launch
[NEUTRAL] Hacker News: Show HN: Open telematics parser that exports to Kestrel Systems and others
https://dev.example/telematics-parser
```

Now the live sources. `--dry-run` prints the alert instead of sending it:

```
python -m monitor run --dry-run
```

Real output on 5 Dec 2026. Nothing matches, because the sample brand does not exist:

```
Checking 2 term(s) at 2026-12-05T18:46+00:00
  google_news: 3 results for 'Kestrel Systems'
  hacker_news: 0 results for 'Kestrel Systems'
  google_news: 7 results for 'Kestrel Fleet'
  hacker_news: 0 results for 'Kestrel Fleet'
  10 fetched, 0 match the terms, 0 new, 0 held from earlier
  Nothing new. No message sent.
  State saved to state/seen.json (0 ids, 0 old ones pruned)
```

To see real mentions, look at the sources for any term. This command touches no file:

```
python -m monitor fetch --term "Raspberry Pi" --limit 2
```

Real output on 5 Dec 2026 (long Google News links trimmed):

```
  google_news: 2 results for 'Raspberry Pi'
  hacker_news: 2 results for 'Raspberry Pi'

[NEUTRAL] Google News, How-To Geek: 3 Raspberry Pi projects I started but never finished (and why)
  https://news.google.com/rss/articles/CBMi...?oc=5  (2026-12-05T11:00:15+00:00)
[NEUTRAL] Google News, XDA: The beautiful Raspberry Pi Fugleramme project now spots North American birds, too
  https://news.google.com/rss/articles/CBMi...?oc=5  (2026-12-05T06:52:36+00:00)
[POSITIVE] Hacker News comment: Show HN: Post-quantum secure boot for the ESP32 and Pico 2
  https://news.ycombinator.com/item?id=50773051  (2026-12-05T13:00:09+00:00)
[NEUTRAL] Hacker News comment: Future of Software Is Open Source
  https://news.ycombinator.com/item?id=50768219  (2026-12-04T23:16:49+00:00)
```

To watch your own brand, put your terms in `config.yaml` and run the dry run again. A dry run records the new mentions as seen, so a second run shows nothing new, and the first real alert holds only what appeared after it. To experiment without touching the real state file, add `--state try.json`.

## How it works

```mermaid
flowchart LR
    A[Google News RSS] --> C[Fetch the newest results per term]
    B[Hacker News search] --> C
    C --> D[Keep include terms, drop exclude terms]
    D --> E["Drop what is in state/seen.json"]
    E --> F[Tag negative, positive or neutral]
    F --> G{Quiet hours?}
    G -- yes --> H[Hold for the next run]
    G -- no --> I[Send to Telegram or Slack]
    H --> J[Save state]
    I --> J
```

A larger drawing is in [docs/how-it-works.svg](docs/how-it-works.svg).

1. For every include term and every enabled source, fetch the newest results (25 per source by default). With `strict_match` on, a phrase of several words is searched for in quotes. A source that fails is said and skipped; the run goes on.
2. Keep mentions whose title or text contains an include term as a whole phrase and none of the exclude terms.
3. Drop anything already in `state/seen.json`. Ids are stable per source: a hash of the link for news, the object id for Hacker News. A mention dated before `keep_days` is left out, so an old article is never announced as new.
4. Classify: the first negative word found wins, then the first positive word, else neutral. With `--llm` and a key, the model gets one call with the new mentions and can overrule the keywords.
5. If it is a quiet hour, remember the mentions as held and stop. Otherwise send one message with the new and held mentions, negatives first.
6. Save the state. Entries older than `keep_days` are pruned, except held ones.

The command ends with exit code 0 when all is well, 1 when every source failed or the alert could not be sent, and 2 when the config or the state file needs fixing. Each problem is one plain line.

## Configuration

Everything is in [config.yaml](config.yaml). It is checked before anything is fetched.

| Key | What it does |
| --- | --- |
| `terms.include` | Phrases to watch. Whole words, any case |
| `terms.exclude` | Drop a mention if it contains any of these |
| `terms.strict_match` | `true`: the phrase must be in the title or text we get back. `false`: trust the source search |
| `sources` | Switch `google_news`, `reddit`, `hacker_news` on or off |
| `limits.per_source` | Newest results kept per source per term per run, 1 to 100 |
| `classify.negative`, `classify.positive` | Word lists. Negative wins |
| `notify.telegram`, `notify.slack` | Which channels to use. With none set up, the alert is printed in the run log |
| `quiet_hours` | `timezone`, `start`, `end` in whole hours. Alerts are held, not lost |
| `state_file`, `keep_days` | Where the seen file lives (beside the config file) and how long ids are kept |

Secrets never go in `config.yaml`. They are `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `SLACK_WEBHOOK_URL`, and for `--llm` either `ANTHROPIC_API_KEY` or `GEMINI_API_KEY`. On GitHub they are repository secrets. On your own machine set them in the shell, or copy [.env.example](.env.example) to `.env` and fill it in. Only those five names are read from `.env`, nothing is written to the environment, and a secret is never printed, not even in an error.

### Telegram setup

1. In Telegram, open a chat with `@BotFather` and send `/newbot`. Answer its two questions: a name for the bot, then a username that ends in `bot`. It replies with a token: a number, a colon, then a long run of letters. Copy it.
2. Open the link to your new bot that BotFather shows and press Start. To get alerts in a group, add the bot to the group and send a message there.
3. In a browser, open `https://api.telegram.org/bot<TOKEN>/getUpdates` with your token in place of `<TOKEN>`. Find `"chat":{"id":` and copy the number after it. A group id starts with a minus sign. If you see `"result":[]`, send the bot another message and reload the page.
4. On GitHub, open your copy of this repo, then Settings, Secrets and variables, Actions, New repository secret. Add `TELEGRAM_BOT_TOKEN` with the token and `TELEGRAM_CHAT_ID` with the number.
5. Open the Actions tab, pick Brand mention monitor, press Run workflow. The run log shows `Sent to Telegram` when there is something new.

For Slack, create an incoming webhook in your workspace, add its address as the secret `SLACK_WEBHOOK_URL`, and set `notify.slack: true`.

## GitHub Actions

[.github/workflows/monitor.yml](.github/workflows/monitor.yml) runs every hour at :07 and on demand. It installs, runs the monitor (and retries once after 60 seconds if every source failed or the alert could not be sent), then commits `state/seen.json` back as `github-actions[bot]` when it changed. The workflow needs `contents: write`, which it declares, and nothing else. The `concurrency` group stops two runs from pushing the state file at the same time.

To run your own copy: fork the repo, put your terms in `config.yaml`, add the secrets above, and switch workflows on in the Actions tab of the fork.

GitHub pauses scheduled workflows on repos with no activity for 60 days; the state commits count as activity, so a repo that finds mentions keeps itself alive.

## Tests

```
python -m pytest -q
```

`tests/fixtures/` holds saved replies in the real formats (Google News RSS, Reddit JSON and Atom, Hacker News Algolia JSON) with fictional content, so the tests run offline and can never send anything. They cover parsing, stable ids, dedupe, the state round trip, held mentions keeping their links, pruning, term matching, classification, the message layout, quiet hours across midnight, every config and state file mistake, failed sends, and that no secret reaches the screen. A second workflow runs them on Windows, macOS and Linux for every push.

## Limits

- Reddit closed its public search feeds in November 2026 and has stopped taking new requests for API access. The source is off in the sample config. Switched on, it is refused and the run says so once. The parsing code is kept in case that changes.
- Google News only gives titles, so a mention that names you in the body but not the headline is missed when `strict_match` is on. It is asked for the US English edition.
- Keyword sentiment is blunt. "Would love to hear if it is any good" reads as positive. Read the ALERT lines yourself; use `--llm` if you want a second opinion.
- Sources are polled, not streamed. GitHub also starts scheduled jobs late or skips them when it is busy: this repo's own hourly job ran three or four times a day. Expect hours of delay, not minutes.
- Telegram messages are split at 3900 characters, so a very busy hour arrives as several messages.
- When both Telegram and Slack are on and only one send fails, the alert counts as delivered and the other channel is not retried.

## Licence

MIT. Copyright 2026 Niket Jain. See [LICENSE](LICENSE).

Personal open-source project.
