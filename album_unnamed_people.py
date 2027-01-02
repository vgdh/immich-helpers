#!/usr/bin/env python3
"""Collect every photo that contains an unnamed person into one Immich album.

Immich's face recognition creates a "person" record for each face cluster it
cannot match. Until you type a name into it, that person has no name -- the
People page shows it as an empty tile with "Add a name". This script finds all
such people, gathers every asset they appear on, and puts those assets into a
single album (default: "unknown people") so they can be reviewed and named in
one place.

Generic by design:
  * no hardcoded instance URL or API key -- read from CLI flags or env vars
  * zero third-party dependencies (Python 3.8+ standard library only)
  * dry-run, and nothing is written until the album add is confirmed
  * idempotent: re-running only adds what is missing ("duplicate" replies are
    counted, not treated as errors)

Usage:
    export IMMICH_URL=https://photos.example.com
    export IMMICH_API_KEY=xxxxxxxx
    python3 album_unnamed_people.py --dry-run
    python3 album_unnamed_people.py --yes

Docs: see README.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

CHUNK_SIZE = 500  # asset ids per PUT /albums/{id}/assets request
TIMEOUT = 120
DEFAULT_ALBUM = "unknown people"

ENV_URL_VARS = ("IMMICH_URL", "IMMICH_BASE_URL")
ENV_KEY_VARS = ("IMMICH_API_KEY", "IMMICH_KEY")

_print_lock = threading.Lock()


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
                "\nhint: the API key is rejected or lacks a required permission. "
                "This script needs: person.read, album.read, album.create, "
                "albumAsset.create, asset.read. Create such a key in Immich -> "
                "Account Settings -> API Keys."
            )
        elif exc.code == 404:
            hint = (
                "\nhint: endpoint not found -- check that IMMICH_URL points at the "
                "Immich server itself, not at a sub-path or reverse-proxied prefix."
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


def chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def log(quiet: bool, message: str) -> None:
    if quiet:
        return
    with _print_lock:
        print(message, flush=True)


# --------------------------------------------------------------------------- #
# Immich queries
# --------------------------------------------------------------------------- #
def fetch_people(url: str, key: str) -> list[dict]:
    """All people visible to the key's user, hidden ones included."""
    people: list[dict] = []
    page = 1
    while True:
        batch = api("GET", f"{url}/people?withHidden=true&page={page}&size=1000", key)
        if not isinstance(batch, dict) or "people" not in batch:
            raise SystemExit(f"error: unexpected response from {url}/people: {batch!r:.200}")
        people.extend(batch["people"])
        if not batch.get("hasNextPage"):
            break
        page += 1
    return people


def person_asset_ids(url: str, key: str, person_id: str) -> list[tuple[str, bool]]:
    """(asset_id, is_image) for every asset the person appears on.

    Uses timeline buckets rather than /search/metadata: search totals are
    unreliable for person-only filters, buckets are exact.
    """
    found: list[tuple[str, bool]] = []
    size = "MONTH"
    buckets = api("GET", f"{url}/timeline/buckets?size={size}&personId={person_id}", key)
    if not isinstance(buckets, list):
        return found
    for bucket in buckets:
        time_bucket = bucket.get("timeBucket")
        if not time_bucket:
            continue
        query = urllib.parse.urlencode(
            {"timeBucket": time_bucket, "size": size, "personId": person_id}
        )
        page = api("GET", f"{url}/timeline/bucket?{query}", key)
        if not isinstance(page, dict):
            continue
        ids = page.get("id") or []
        is_image = page.get("isImage") or []
        for index, asset_id in enumerate(ids):
            image = is_image[index] if index < len(is_image) else True
            found.append((asset_id, bool(image)))
    return found


def find_or_create_album(url: str, key: str, name: str, create: bool) -> dict | None:
    """Album whose name matches `name` (case-insensitive), or None."""
    albums = api("GET", f"{url}/albums", key)
    if isinstance(albums, list):
        for album in albums:
            if (album.get("albumName") or "").strip().casefold() == name.strip().casefold():
                return album
    if not create:
        return None
    created = api("POST", f"{url}/albums", key, {"albumName": name})
    if not isinstance(created, dict) or not created.get("id"):
        raise SystemExit(f"error: could not create album {name!r}: {created!r:.200}")
    return created


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Put every asset that contains an unnamed person into one Immich album."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "environment variables:\n"
            "  IMMICH_URL       base URL of the Immich server (required unless --url)\n"
            "  IMMICH_API_KEY   API key (required unless --api-key); needs person.read,\n"
            "                   album.read, album.create, albumAsset.create, asset.read\n"
            "\n"
            "examples:\n"
            "  python3 album_unnamed_people.py --dry-run\n"
            "  python3 album_unnamed_people.py --album 'Без имени' --yes\n"
            "  python3 album_unnamed_people.py --only-visible --include-videos\n"
        ),
    )
    parser.add_argument("--url", default=None, help="Immich base URL (default: $IMMICH_URL)")
    parser.add_argument("--api-key", default=None, help="Immich API key (default: $IMMICH_API_KEY)")
    parser.add_argument(
        "--album",
        default=DEFAULT_ALBUM,
        metavar="NAME",
        help=f"target album name, created if missing (default: {DEFAULT_ALBUM!r})",
    )
    parser.add_argument(
        "--only-visible",
        action="store_true",
        help="use only people that are not hidden in the People page",
    )
    parser.add_argument(
        "--include-hidden",
        action="store_true",
        help="no-op, kept for compatibility: hidden people are included by default",
    )
    parser.add_argument(
        "--include-videos",
        action="store_true",
        help="also add videos, not only photos",
    )
    parser.add_argument(
        "--threads", type=int, default=8, metavar="N", help="parallel requests (default: 8)"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="use at most N unnamed people (handy for a trial run)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=15,
        metavar="N",
        help="how many unnamed people to list, biggest first (default: 15)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would be added; write nothing",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true", help="skip the interactive confirmation prompt"
    )
    parser.add_argument("--quiet", "-q", action="store_true", help="print only summary lines")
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
            "(Immich -> Account Settings -> API Keys)"
        )
    if args.limit is not None and args.limit < 1:
        raise SystemExit("error: --limit must be >= 1")
    if args.threads < 1:
        raise SystemExit("error: --threads must be >= 1")

    if not args.quiet:
        print(f"Immich API : {url}")

    people = fetch_people(url, key)
    unnamed = [p for p in people if not (p.get("name") or "").strip()]
    hidden = [p for p in unnamed if p.get("isHidden")]
    usable = [p for p in unnamed if not p.get("isHidden")] if args.only_visible else unnamed

    print(
        f"People visible to this key: {len(people)}  |  unnamed: {len(unnamed)} "
        f"(hidden: {len(hidden)})  |  used: {len(usable)}"
    )
    if hidden and args.only_visible:
        print(f"  {len(hidden)} hidden unnamed people skipped -- drop --only-visible to use them")

    if args.limit is not None:
        usable = usable[: args.limit]

    if not usable:
        print("No unnamed people -- nothing to do.")
        return 0

    # ------------------------------------------------------------------ scan
    results: dict[str, list[tuple[str, bool]]] = {}
    errors: list[str] = []
    done = 0

    def work(person: dict) -> None:
        nonlocal done
        person_id = person.get("id")
        try:
            results[person_id] = person_asset_ids(url, key, person_id)
        except SystemExit as exc:  # raised by api() on HTTP failure
            errors.append(f"{person_id}: {exc}")
        done += 1
        if not args.quiet and (done % 25 == 0 or done == len(usable)):
            log(False, f"  scanned {done}/{len(usable)} unnamed people")

    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        list(pool.map(work, usable))

    if errors:
        print(f"warning: {len(errors)} person(s) could not be scanned, e.g. {errors[0][:200]}")

    per_person: list[tuple[str, int]] = []
    assets: dict[str, bool] = {}  # asset_id -> is_image
    for person_id, pairs in results.items():
        per_person.append((person_id, len({a for a, _ in pairs})))
        for asset_id, is_image in pairs:
            assets[asset_id] = assets.get(asset_id, False) or is_image

    photos = [a for a, is_image in assets.items() if is_image]
    videos = [a for a, is_image in assets.items() if not is_image]
    selected = list(assets) if args.include_videos else photos

    print(
        f"Assets found: {len(assets)}  (photos: {len(photos)}, videos: {len(videos)})"
        f"  ->  selected: {len(selected)}"
    )
    if videos and not args.include_videos:
        print(f"  {len(videos)} video(s) skipped -- add --include-videos to include them")

    names = {p["id"]: p for p in people}
    per_person.sort(key=lambda item: item[1], reverse=True)
    if not args.quiet and args.top:
        print(f"Biggest unnamed clusters (top {min(args.top, len(per_person))}):")
        for person_id, count in per_person[: args.top]:
            person = names.get(person_id, {})
            marker = " (hidden)" if person.get("isHidden") else ""
            print(f"  {count:>6} assets  {person_id[:8]}{marker}")

    if not selected:
        print("Nothing to add.")
        return 0

    album = find_or_create_album(url, key, args.album, create=not args.dry_run)
    if album:
        print(f"Album: {album.get('albumName')!r} ({album.get('id')})")
    else:
        print(f"Album: {args.album!r} does not exist yet (would be created)")

    if args.dry_run:
        print(
            "Dry run: nothing was written. Re-run without --dry-run to create/append the album."
        )
        return 0

    if not args.yes:
        print(
            f"\nThis adds {len(selected)} asset(s) to the album {args.album!r}. "
            "No asset, face or person data is modified -- album membership only."
        )
        try:
            answer = input(f"Type 'yes' to add {len(selected)} asset(s): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\naborted.")
            return 130
        if answer != "yes":
            print("aborted.")
            return 1

    album_id = album["id"]
    added = duplicate = failed = 0
    failures: list[tuple[str, str]] = []
    for batch in chunks(selected, CHUNK_SIZE):
        response = api("PUT", f"{url}/albums/{album_id}/assets", key, {"ids": batch})
        if not isinstance(response, list):
            raise SystemExit(f"error: unexpected response from album add: {response!r:.300}")
        for item in response:
            if item.get("success"):
                added += 1
            elif (item.get("error") or "").lower() == "duplicate":
                duplicate += 1
            else:
                failed += 1
                failures.append((item.get("id", "?"), str(item.get("error"))))
        if not args.quiet:
            print(f"  processed {added + duplicate + failed}/{len(selected)}")

    final = find_or_create_album(url, key, args.album, create=False) or {}
    print(
        f"Done: {added} added, {duplicate} already in the album, {failed} rejected. "
        f"Album {args.album!r} now holds {final.get('assetCount', '?')} asset(s)."
    )
    if failures:
        print("Rejected assets (first 5):")
        for asset_id, error in failures[:5]:
            print(f"  {asset_id}  {error}")
        print(
            "hint: 'no_permission' means the asset belongs to another user and is not "
            "shared with this key's account through an album or partner sharing."
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted.")
        sys.exit(130)
