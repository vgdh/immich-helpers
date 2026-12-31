#!/usr/bin/env python3
"""Remove every stack from an Immich library ("unstack all photos").

Generic by design:
  * no hardcoded instance URL or API key -- read from CLI flags or env vars
  * zero third-party dependencies (Python 3.8+ standard library only)
  * dry-run and explicit confirmation before anything is deleted

Usage:
    export IMMICH_URL=https://photos.example.com
    export IMMICH_API_KEY=xxxxxxxx
    python3 unstack_all_photos.py --dry-run

Docs: see README.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

CHUNK_SIZE = 100  # stacks per DELETE request
TIMEOUT = 60

ENV_URL_VARS = ("IMMICH_URL", "IMMICH_BASE_URL")
ENV_KEY_VARS = ("IMMICH_API_KEY", "IMMICH_KEY")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def env(*names: str) -> str | None:
    """First non-empty value among the given environment variables."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def normalize_url(raw: str) -> str:
    """Turn any user-supplied base URL into the Immich API root."""
    raw = raw.strip().rstrip("/")
    if not raw.startswith(("http://", "https://")):
        raw = "http://" + raw
    if not raw.endswith("/api"):
        raw += "/api"
    return raw


def api(method: str, url: str, key: str, body: dict | None = None) -> object:
    """Minimal JSON client for the Immich API with readable errors."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("x-api-key", key)
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")

    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        detail = raw[:600].decode("utf-8", "replace").strip()
        hint = ""
        if exc.code in (401, 403):
            hint = (
                "\nhint: the API key is rejected or lacks the 'stack.delete' / "
                "'asset.read' permissions. Create a key with those permissions "
                "in Immich -> Account Settings -> API Keys."
            )
        elif exc.code == 404:
            hint = (
                "\nhint: /api/stacks not found -- check that IMMICH_URL points at "
                "the Immich server itself, not at a sub-path or reverse-proxied prefix."
            )
        raise SystemExit(f"error: HTTP {exc.code} {exc.reason} on {method} {url}\n{detail}{hint}")
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"error: cannot reach {url} ({exc.reason}).\n"
            "hint: check IMMICH_URL, the scheme (http vs https), the port, and that "
            "the server is up."
        )

    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise SystemExit(f"error: non-JSON response from {method} {url}: {raw[:200]!r}")


def stack_size(stack: dict) -> int:
    """Asset count of a stack, across Immich API versions."""
    if isinstance(stack.get("assetCount"), int):
        return stack["assetCount"]
    assets = stack.get("assets")
    return len(assets) if isinstance(assets, list) else 0


def stack_label(stack: dict) -> str:
    """Best-effort human label for a stack (primary asset file name)."""
    assets = stack.get("assets")
    if isinstance(assets, list) and assets:
        for asset in assets:
            if asset.get("id") == stack.get("primaryAssetId"):
                return asset.get("originalFileName") or asset.get("id", "")[:8]
        first = assets[0]
        return first.get("originalFileName") or first.get("id", "")[:8]
    return "-"


def chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Delete (unstack) every stack in an Immich library.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "environment variables:\n"
            "  IMMICH_URL       base URL of the Immich server (required unless --url)\n"
            "  IMMICH_API_KEY   API key with asset.read + stack.delete (required unless --api-key)\n"
            "\n"
            "examples:\n"
            "  python3 unstack_all_photos.py --dry-run\n"
            "  python3 unstack_all_photos.py --url http://immich.lan:2283 --yes\n"
            "  IMMICH_URL=https://photos.example.com IMMICH_API_KEY=abc python3 unstack_all_photos.py\n"
        ),
    )
    parser.add_argument("--url", default=None, help="Immich base URL (default: $IMMICH_URL)")
    parser.add_argument(
        "--api-key", default=None, help="Immich API key (default: $IMMICH_API_KEY)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="only list what would be unstacked; never delete anything",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true", help="skip the interactive confirmation prompt"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="act on at most N stacks (handy for a trial run)",
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true", help="print only the summary lines"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    url_raw = (args.url or env(*ENV_URL_VARS) or "").strip()
    key = (args.api_key or env(*ENV_KEY_VARS) or "").strip()

    if not url_raw:
        raise SystemExit(
            "error: no Immich URL given.\n"
            "use --url or export IMMICH_URL=https://your-immich-host[:port]"
        )
    url = normalize_url(url_raw)
    if not key:
        raise SystemExit(
            "error: no API key given.\n"
            "use --api-key or export IMMICH_API_KEY=... "
            "(Immich -> Account Settings -> API Keys; needs asset.read + stack.delete)"
        )
    if args.limit is not None and args.limit < 1:
        raise SystemExit("error: --limit must be >= 1")

    if not args.quiet:
        print(f"Immich API : {url}")

    stacks = api("GET", f"{url}/stacks", key)
    if not isinstance(stacks, list):
        raise SystemExit(f"error: unexpected response from {url}/stacks: {type(stacks).__name__}")

    if args.limit is not None:
        stacks = stacks[: args.limit]

    if not stacks:
        print("No stacks found -- nothing to do.")
        return 0

    total_assets = sum(stack_size(s) for s in stacks)
    print(f"Stacks found: {len(stacks)}  (assets affected: {total_assets})")

    if not args.quiet:
        for stack in stacks:
            print(
                f"  {stack.get('id', '?')}  assets={stack_size(stack):<4}  {stack_label(stack)}"
            )

    if args.dry_run:
        print("Dry run: nothing was deleted. Re-run without --dry-run to unstack.")
        return 0

    if not args.yes:
        print(
            "\nThis deletes the stacks listed above. The photos themselves are NOT "
            "deleted -- they only lose their stack grouping."
        )
        try:
            answer = input(f"Type 'yes' to unstack {len(stacks)} stack(s): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\naborted.")
            return 130
        if answer != "yes":
            print("aborted.")
            return 1

    ids = [stack["id"] for stack in stacks if stack.get("id")]
    deleted = 0
    for batch in chunks(ids, CHUNK_SIZE):
        api("DELETE", f"{url}/stacks", key, {"ids": batch})
        deleted += len(batch)
        if not args.quiet:
            print(f"  deleted {deleted}/{len(ids)}")

    remaining = api("GET", f"{url}/stacks", key)
    remaining_count = len(remaining) if isinstance(remaining, list) else "?"
    print(f"Done: {deleted} stack(s) removed. Stacks remaining on server: {remaining_count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
