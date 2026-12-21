"""Reading secrets from scripts/podcast_lib/.env without spreading them, and what child processes may inherit.

- read_env_file: the .env is opened through open_private (0600, owned by the user, no symlink) and parsed
  with dotenv_values, so nothing is written into os.environ.
- subprocess_env: the environment for a child process. Credentials (*_API_KEY, *_PAT, *_TOKEN, SPOTIFY_*) are
  dropped; a caller that needs one passes it explicitly in `extra`.

Limit: other modules still call python-dotenv's load_dotenv, which does put every key into this process's
os.environ. The scrub below is what stops a secret reaching a child process.
"""
from __future__ import annotations

import io
import os
import re
from pathlib import Path
from typing import Mapping, Optional

from dotenv import dotenv_values

from scripts.podcast_lib.release.private import open_private

SECRET_NAME = re.compile(r"(?:_API_KEY|_PAT|_TOKEN)$|^SPOTIFY_")
# Buffer's key names, one per account (buffer_client.ACCOUNT_KEYS must match; tests/test_buffer_accounts.py::test_the_two_copies_of_the_key_names_agree checks it). Kept here because
# buffer_client imports this module.
BUFFER_KEY_NAMES = ("CHAD_TINDEL_NET_BUFFER_API_KEY", "BUFFER_API_KEY", "CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY")
# Keys this process reads itself through read_env_file; never copied into os.environ by load_nonsecret_env.
READ_ONLY_KEYS = frozenset({"ASANA_PAT", *BUFFER_KEY_NAMES})
# Never given to a child, whatever the parent has set: the visible-window switch is for a person watching a run.
NOT_INHERITED = frozenset({"SIB_YOUTUBE_HEADED"})


def read_env_file(path: Path) -> dict[str, str]:
    """Key/value pairs from a .env file. Missing file is {}. Refuses a symlink or a file not 0600 (raises OSError)."""
    if not path.exists() and not path.is_symlink():
        return {}
    fd = open_private(path, os.O_RDONLY)
    with os.fdopen(fd) as f:
        values = dotenv_values(stream=io.StringIO(f.read()))
    return {k: v for k, v in values.items() if k and v is not None}


def load_nonsecret_env(path: Path) -> None:
    """load_dotenv for everything except READ_ONLY_KEYS: those stay in the file until a reader asks for them."""
    if not path.exists():
        return
    for k, v in read_env_file(path).items():
        if k not in READ_ONLY_KEYS and k not in os.environ:
            os.environ[k] = v


def is_secret_name(name: str) -> bool:
    return bool(SECRET_NAME.search(name))


def subprocess_env(extra: Optional[Mapping[str, str]] = None,
                   environ: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """The environment a child process gets: no credentials, plus whatever `extra` names explicitly."""
    source = os.environ if environ is None else environ
    env = {k: v for k, v in source.items()
           if not is_secret_name(k) and k not in READ_ONLY_KEYS and k not in NOT_INHERITED}
    env.update(extra or {})
    return env
