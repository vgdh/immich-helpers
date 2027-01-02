#!/usr/bin/env python3
"""Keep an Immich album of photos whose faces are all (or mostly) unnamed.

Immich's face recognition creates a "person" record for every face cluster it
cannot match. Until you type a name into it, that person has no name -- the
People page shows an empty tile with "Add a name". This script finds those
people, decides which assets are worth reviewing, and keeps one album in sync
with that decision.

Selection rule (default): an asset is kept when

    it has at least --min-unnamed unnamed people (default 6, i.e. "more than 5")
    OR it has no named person at all.

So a photo of a named friend with one stray unnamed face in the background is
*not* selected, while a group photo full of strangers is.

Generic by design:
  * no hardcoded instance URL or API key -- read from CLI flags or env vars
  * zero third-party dependencies (Python 3.8+ standard library only)
  * only assets owned by the key's own account by default: foreign assets can be
    viewed but their metadata and tags are owner-only in Immich, so they are
    useless for the review-and-name workflow (`--all-owners` lifts this)
  * dry-run, and nothing is written until the album sync is confirmed
  * idempotent: re-running only adds what is missing and (with --prune) removes
    what no longer matches the rule

Usage:
    export IMMICH_URL=https://photos.example.com
    export IMMICH_API_KEY=xxxxxxxx
    python3 album_unnamed_people.py --dry-run
    python3 album_unnamed_people.py --prune --yes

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

CHUNK_SIZE = 500  # asset ids per album request
TIMEOUT = 120
DEFAULT_ALBUM = "unknown people"
DEFAULT_MIN_UNNAMED = 6  # "more than 5 unnamed people on the photo"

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
                "albumAsset.create, albumAsset.delete, asset.read. Create such a "
                "key in Immich -> Account Settings -> API Keys."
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


def person_asset_ids(url: str, key: str, person_id: str) -> list[tuple[str, bool, str | None, str | None]]:
    """(asset_id, is_image, owner_id, visibility) for every asset the person appears on.

    Uses timeline buckets rather than /search/metadata: search totals are
    unreliable for person-only filters, buckets are exact. The bucket response is
    columnar and carries `ownerId` and `visibility` columns (visibility is
    "timeline", "archive", "hidden" or "locked"), so neither ownership nor the
    archived flag costs an extra request.
    """
    found: list[tuple[str, bool, str | None, str | None]] = []
    buckets = api("GET", f"{url}/timeline/buckets?size=MONTH&personId={person_id}", key)
    if not isinstance(buckets, list):
        return found
    for bucket in buckets:
        time_bucket = bucket.get("timeBucket")
        if not time_bucket:
            continue
        query = urllib.parse.urlencode(
            {"timeBucket": time_bucket, "size": "MONTH", "personId": person_id}
        )
        page = api("GET", f"{url}/timeline/bucket?{query}", key)
        if not isinstance(page, dict):
            continue
        ids = page.get("id") or []
        is_image = page.get("isImage") or []
        owners = page.get("ownerId") or []
        visibility = page.get("visibility") or []
        for index, asset_id in enumerate(ids):
            image = is_image[index] if index < len(is_image) else True
            owner = owners[index] if index < len(owners) else None
            vis = visibility[index] if index < len(visibility) else None
            found.append((asset_id, bool(image), owner, vis))
    return found


def fetch_me(url: str, key: str) -> dict:
    """The account behind the API key -- used for the owner filter."""
    me = api("GET", f"{url}/users/me", key)
    if not isinstance(me, dict) or not me.get("id"):
        raise SystemExit(f"error: could not read /users/me: {me!r:.200}")
    return me


def collect_exclusions(values: list[str], path: str | None) -> set[str]:
    """Person ids to ignore, from --exclude-person (repeatable, comma-friendly)
    and from --exclude-file (one per line, '#' comments)."""
    ids: set[str] = set()
    for value in values or []:
        for part in value.replace(",", " ").split():
            if part.strip():
                ids.add(part.strip().lower())
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.split("#", 1)[0].strip()
                    if line:
                        ids.add(line.lower())
        except OSError as exc:
            raise SystemExit(f"error: cannot read --exclude-file {path}: {exc}")
    return ids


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


def album_asset_ids(url: str, key: str, album_id: str) -> list[str]:
    """Every asset currently in the album.

    `/api/albums/{id}` returns `assets: []` on recent versions, so the album is
    read through search with an album-confined filter -- the one scope where
    search substitutes the album access check for ownership.
    """
    ids: list[str] = []
    cursor = None
    while True:
        body: dict = {"size": 1000, "filter": {"albumIds": {"any": [album_id]}}}
        if cursor:
            body["cursor"] = cursor
        response = api("POST", f"{url}/search/metadata", key, body)
        if not isinstance(response, dict):
            break
        assets = response.get("assets")
        if isinstance(assets, dict):  # v3 shape: {total, count, items, facets}
            ids.extend(item["id"] for item in assets.get("items") or [] if item.get("id"))
        elif isinstance(assets, list):  # older shape: plain list
            ids.extend(item["id"] for item in assets if item.get("id"))
        cursor = response.get("nextCursor")
        if not cursor:
            break
    return ids


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Keep an Immich album of photos whose faces are all (or mostly) unnamed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "selection rule: keep an asset when it has at least --min-unnamed unnamed\n"
            "people, OR no named person at all (the second branch is dropped by\n"
            "--require-named). --all keeps the old behaviour: every asset with any\n"
            "unnamed person.\n"
            "\n"
            "environment variables:\n"
            "  IMMICH_URL       base URL of the Immich server (required unless --url)\n"
            "  IMMICH_API_KEY   API key (required unless --api-key); needs person.read,\n"
            "                   album.read, album.create, albumAsset.create,\n"
            "                   albumAsset.delete, asset.read\n"
            "\n"
            "examples:\n"
            "  python3 album_unnamed_people.py --dry-run\n"
            "  python3 album_unnamed_people.py --prune --yes\n"
            "  python3 album_unnamed_people.py --min-unnamed 3 --only-visible --prune\n"
            "  python3 album_unnamed_people.py --all-owners --all --include-videos\n"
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
        "--min-unnamed",
        type=int,
        default=DEFAULT_MIN_UNNAMED,
        metavar="N",
        help=(
            "keep an asset when it has at least N unnamed people "
            f"(default {DEFAULT_MIN_UNNAMED}, i.e. 'more than 5'; 0 disables this branch)"
        ),
    )
    parser.add_argument(
        "--require-named",
        action="store_true",
        help="drop the 'no named person at all' branch: only the --min-unnamed rule applies",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="ignore the rule: keep every asset that has any unnamed person",
    )
    parser.add_argument(
        "--all-owners",
        action="store_true",
        help=(
            "consider assets owned by every user, not only the API key's own account "
            "(by default foreign assets are skipped: their metadata and tags are not editable)"
        ),
    )
    parser.add_argument(
        "--include-archived",
        action="store_true",
        help="also consider archived assets (default: archived photos are skipped)",
    )
    parser.add_argument(
        "--exclude-person",
        action="append",
        default=[],
        metavar="ID",
        help=(
            "ignore this person id when applying the rule; repeatable and accepts a "
            "comma-separated list. Use it for clusters that must stay out of the album"
        ),
    )
    parser.add_argument(
        "--exclude-file",
        default=None,
        metavar="PATH",
        help="file with person ids to exclude, one per line ('#' starts a comment)",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="also remove album assets that no longer match the rule",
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
        "--include-videos", action="store_true", help="also add videos, not only photos"
    )
    parser.add_argument(
        "--threads", type=int, default=8, metavar="N", help="parallel requests (default: 8)"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="use at most N unnamed people (trial run; cannot be combined with --prune)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=15,
        metavar="N",
        help="how many unnamed people to list, biggest first (default: 15)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="report what would change; write nothing"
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
    if args.min_unnamed < 0:
        raise SystemExit("error: --min-unnamed must be >= 0")
    if args.prune and args.limit is not None:
        raise SystemExit(
            "error: --prune cannot be combined with --limit\n"
            "a partial scan would remove assets that a full run would keep."
        )

    if not args.quiet:
        print(f"Immich API : {url}")

    me = None if args.all_owners else fetch_me(url, key)

    people = fetch_people(url, key)
    unnamed = [p for p in people if not (p.get("name") or "").strip()]
    hidden = [p for p in unnamed if p.get("isHidden")]
    used_unnamed = [p for p in unnamed if not p.get("isHidden")] if args.only_visible else unnamed

    print(
        f"People visible to this key: {len(people)}  |  unnamed: {len(unnamed)} "
        f"(hidden: {len(hidden)})  |  used: {len(used_unnamed)}"
    )
    if hidden and args.only_visible:
        print(f"  {len(hidden)} hidden unnamed people skipped -- drop --only-visible to use them")
    if args.limit is not None:
        used_unnamed = used_unnamed[: args.limit]

    excluded = collect_exclusions(args.exclude_person, args.exclude_file)
    if excluded:
        dropped = [p["id"] for p in used_unnamed if p["id"].lower() in excluded]
        used_unnamed = [p for p in used_unnamed if p["id"].lower() not in excluded]
        print(
            f"Excluded {len(excluded)} person id(s) from the rule"
            + (f" ({len(dropped)} of them unnamed)" if dropped else " (none of them unnamed)")
        )

    if not used_unnamed:
        print("No unnamed people -- nothing to do.")
        return 0

    # --------------------------------------------------------------- collect
    # One pass over every person, named ones included: asset -> set of person
    # ids. Cheaper and more exact than fetching /assets/{id} per candidate.
    people_by_id = {p["id"]: p for p in people if p.get("id")}
    scan_people = [p for p in people if p["id"].lower() not in excluded]
    asset_persons: dict[str, set[str]] = {}
    asset_is_image: dict[str, bool] = {}
    asset_owner: dict[str, str] = {}
    asset_visibility: dict[str, str] = {}
    errors: list[str] = []
    done = 0

    def work(person: dict) -> None:
        nonlocal done
        person_id = person["id"]
        try:
            triples = person_asset_ids(url, key, person_id)
        except SystemExit as exc:  # raised by api() on HTTP failure
            errors.append(f"{person_id}: {exc}")
            triples = []
        for asset_id, is_image, owner, vis in triples:
            asset_persons.setdefault(asset_id, set()).add(person_id)
            asset_is_image[asset_id] = asset_is_image.get(asset_id, False) or is_image
            if owner:
                asset_owner.setdefault(asset_id, owner)
            if vis:
                asset_visibility.setdefault(asset_id, vis)
        done += 1
        if not args.quiet and (done % 100 == 0 or done == len(scan_people)):
            log(False, f"  scanned {done}/{len(scan_people)} people")

    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        list(pool.map(work, scan_people))

    if errors:
        print(f"warning: {len(errors)} person(s) could not be scanned, e.g. {errors[0][:200]}")

    unnamed_ids = {p["id"] for p in used_unnamed}

    def named_count_of(persons: set[str]) -> int:
        return sum(
            1
            for pid in persons
            if pid not in unnamed_ids and (people_by_id.get(pid, {}).get("name") or "").strip()
        )

    # -------------------------------------------------------------- classify
    candidates = {a for a, persons in asset_persons.items() if persons & unnamed_ids}

    if not args.include_archived:
        archived = {a for a in candidates if asset_visibility.get(a) == "archive"}
        candidates -= archived
        if archived:
            print(
                f"Archived: {len(archived)} asset(s) skipped -- archived photos stay out of "
                "the album; add --include-archived to include them"
            )
    else:
        print("Archived: included (--include-archived)")

    if me:
        unknown_owner = sum(1 for a in candidates if a not in asset_owner)
        mine = {a for a in candidates if asset_owner.get(a) == me["id"]}
        foreign = len(candidates) - len(mine)
        candidates = mine
        who = (me.get("name") or me.get("email") or me["id"]).strip()
        print(
            f"Owner filter: only assets owned by {who} ({me['id'][:8]}); "
            f"{foreign} asset(s) owned by other users skipped -- add --all-owners to include them"
        )
        if unknown_owner:
            print(
                f"  warning: {unknown_owner} asset(s) came back without an ownerId and were "
                "treated as foreign"
            )
    else:
        print("Owner filter: off (--all-owners) -- assets of every user are considered")

    selected: set[str] = set()
    many_unnamed = no_named = 0
    for asset_id in candidates:
        if args.all:
            selected.add(asset_id)
            continue
        persons = asset_persons.get(asset_id, set())
        if args.min_unnamed and len(persons & unnamed_ids) >= args.min_unnamed:
            selected.add(asset_id)
            many_unnamed += 1
        elif not args.require_named and named_count_of(persons) == 0:
            selected.add(asset_id)
            no_named += 1

    videos = [a for a in selected if not asset_is_image.get(a, True)]
    if not args.include_videos:
        selected = {a for a in selected if asset_is_image.get(a, True)}

    rule = (
        "every asset with any unnamed person"
        if args.all
        else (
            f"unnamed >= {args.min_unnamed}"
            + ("" if args.require_named else " OR no named person on the photo")
        )
    )
    print(f"Rule: {rule}")
    print(f"Assets with an unnamed person: {len(candidates)}  ->  selected: {len(selected)}")
    if not args.all:
        print(f"  kept by rule: {many_unnamed} with {args.min_unnamed}+ unnamed, {no_named} with no named person")
    if videos and not args.include_videos:
        print(f"  {len(videos)} video(s) skipped -- add --include-videos to include them")

    if not args.quiet and args.top:
        ranked = []
        for person_id in unnamed_ids:
            count = sum(1 for a in selected if person_id in asset_persons.get(a, ()))
            if count:
                ranked.append((person_id, count))
        ranked.sort(key=lambda item: item[1], reverse=True)
        if ranked:
            print(f"Biggest unnamed clusters in the selection (top {min(args.top, len(ranked))}):")
            for person_id, count in ranked[: args.top]:
                marker = " (hidden)" if people_by_id.get(person_id, {}).get("isHidden") else ""
                print(f"  {count:>6} assets  {person_id[:8]}{marker}")

    # ----------------------------------------------------------------- album
    album = find_or_create_album(url, key, args.album, create=not args.dry_run)
    if album:
        print(f"Album: {album.get('albumName')!r} ({album.get('id')})")
    else:
        print(f"Album: {args.album!r} does not exist yet (would be created)")

    in_album: list[str] = []
    stale: list[str] = []
    if album and album.get("id"):
        in_album = album_asset_ids(url, key, album["id"])
        stale = [a for a in in_album if a not in selected]
        print(f"Album now holds {len(in_album)} asset(s); {len(stale)} of them no longer match")

    in_album_set = set(in_album)
    to_add = [a for a in sorted(selected) if a not in in_album_set]
    print(f"To add: {len(to_add)}" + (f", to remove: {len(stale)}" if args.prune else ""))

    if not to_add and not (args.prune and stale):
        print("Nothing to change.")
        return 0

    if args.dry_run:
        print(
            "Dry run: nothing was written."
            if args.prune
            else "Dry run: nothing was written (pass --prune to also remove stale assets)."
        )
        return 0

    if not args.yes:
        action = f"add {len(to_add)}"
        if args.prune:
            action += f" and remove {len(stale)}"
        print(
            f"\nThis will {action} asset(s) in the album {args.album!r}. "
            "No asset, face or person data is modified -- album membership only."
        )
        try:
            answer = input("Type 'yes' to continue: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\naborted.")
            return 130
        if answer != "yes":
            print("aborted.")
            return 1

    album_id = album["id"]
    added = duplicate = failed = 0
    failures: list[tuple[str, str]] = []
    for batch in chunks(to_add, CHUNK_SIZE):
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
            print(f"  added {added + duplicate + failed}/{len(to_add)}")

    removed = remove_failed = 0
    if args.prune and stale:
        for batch in chunks(stale, CHUNK_SIZE):
            response = api("DELETE", f"{url}/albums/{album_id}/assets", key, {"ids": batch})
            if not isinstance(response, list):
                raise SystemExit(f"error: unexpected response from album remove: {response!r:.300}")
            for item in response:
                if item.get("success"):
                    removed += 1
                else:
                    remove_failed += 1
            if not args.quiet:
                print(f"  removed {removed + remove_failed}/{len(stale)}")

    final = find_or_create_album(url, key, args.album, create=False) or {}
    summary = f"Done: {added} added, {duplicate} already there, {failed} rejected"
    if args.prune:
        summary += f", {removed} removed"
        if remove_failed:
            summary += f", {remove_failed} removal(s) failed"
    print(f"{summary}. Album {args.album!r} now holds {final.get('assetCount', '?')} asset(s).")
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
