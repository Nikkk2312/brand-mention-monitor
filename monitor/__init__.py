"""brand-mention-monitor: hourly brand mention checks with no paid tool.

Sources: Google News RSS and Hacker News (Algolia). The Reddit search code is
kept, but Reddit closed its public feeds in November 2026. Dedupe with a state
file, keyword classification, Telegram or Slack alerts.
"""

__version__ = "0.2.0"
