"""Mistakes the person running the tool can fix. Shown as one plain line, never as a traceback."""


class ConfigError(Exception):
    """A problem with config.yaml, the state file or a command line value."""
