"""One read-only call pair against Buffer: get_account and list_channels. Nothing is written.

Usage: python3 -m scripts.smoke_buffer_readonly --run

Prints channel name, display name, service and type. Never prints the key, the account email, or avatars.
Refuses to run without --run, so an accidental invocation makes no network call.
"""
from __future__ import annotations

import sys

from scripts.podcast_lib import buffer_client as bc


def main(argv: list[str]) -> int:
    if "--run" not in argv:
        print("refused: pass --run to make the two read-only Buffer calls (get_account, list_channels)")
        return 2
    try:
        with bc.BufferClient(bc.load_key()) as client:
            org_id, _ = bc.resolve_org(client)
            channels = client.list_channels(org_id)
    except bc.BufferError as e:
        print(f"failed: {e}")
        return 1
    print(f"channels: {len(channels)}")
    for ch in channels:
        flags = "  [disconnected]" if ch.is_disconnected else ""
        print(f"  {ch.service:<10} {ch.type:<8} name={ch.name!r} displayName={ch.display_name!r}{flags}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
