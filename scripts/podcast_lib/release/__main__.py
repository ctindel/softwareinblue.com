"""`python3 -m scripts.podcast_lib.release ...` — same CLI that `podcast.py` would expose (it is not registered there)."""
from pathlib import Path

from ..secrets_env import load_nonsecret_env

load_nonsecret_env(Path(__file__).resolve().parent.parent / ".env")

from .cli import app  # noqa: E402

app()
