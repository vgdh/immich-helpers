# immich-helpers

Small, dependency-free helper scripts for [Immich](https://immich.app/).

Every script is generic: no hardcoded server address, no hardcoded API key.
Configuration comes from command-line flags or environment variables, so the
same file works against `http://localhost:2283`, a LAN host, or a
reverse-proxied domain.

## Requirements

- Python 3.8+ (standard library only — nothing to `pip install`)
- An Immich API key: **Immich → Account Settings → API Keys**

## Scripts

### `album_unnamed_people.py`

Keeps one album (default name: `unknown people`) in sync with the assets whose
faces are **all, or mostly, unnamed**, so the clusters can be reviewed and named
in one place instead of hunting them in the People page.

Immich's face recognition creates a person record for every face cluster it
cannot match; until you type a name into it, it stays an empty tile. This script
lists every person (`GET /api/people?withHidden=true`), collects the assets each
of them appears on (timeline buckets per person — exact, unlike
`/search/metadata` totals), and builds an asset → people map. It then applies the
selection rule and syncs the album. **Nothing is modified on the assets, faces or
people** — only album membership.

#### Selection rule

An asset is selected when **either** condition holds:

- it has at least `--min-unnamed` unnamed people (default `6`, i.e. *more than 5*), **or**
- it has **no named person at all**.

So a photo of a named friend with one stray unnamed face in the background stays
out of the album, while a group photo of strangers, or a photo with nothing but
unnamed faces, goes in. Two flags change that:

- `--require-named` — drop the second branch; only `--min-unnamed` applies.
- `--all` — ignore the rule entirely and take every asset with any unnamed
  person (the behaviour of older versions).

#### Owner filter

By default only assets **owned by the API key's own account** are considered
(`GET /api/users/me` is the owner id; the timeline bucket response carries the
`ownerId` column, so the check costs no extra requests). Assets of other users
reach your people list through shared people, partner sharing and shared albums,
but in Immich asset metadata — tags, description, date, archive, rating — is
**owner-only**, so a foreign photo cannot be tagged or archived from your
account. `--all-owners` lifts the filter and considers every asset the key can
read. The run prints how many foreign assets it skipped.

#### Archived photos

Assets with `visibility == "archive"` are skipped by default: archiving is how you
say "keep it, but out of the way", and a review queue for naming people should
not drag them back into sight. `--include-archived` includes them. The flag comes
free from the `visibility` column of the timeline bucket response (values:
`timeline`, `archive`, `hidden`, `locked`), so no extra requests.

#### Keeping a cluster out

Some unnamed clusters are junk you never want in the album — a statue, a poster,
a stranger on a TV screen. Name them if you can; if you would rather not create a
person for it, exclude the id instead:

```bash
python3 album_unnamed_people.py --exclude-person 429da0f8-d899-4d8a-9566-6460b784120b --prune
python3 album_unnamed_people.py --exclude-file excluded-people.txt --prune
```

An excluded person is dropped from the scan entirely, so their faces count
neither as unnamed nor as named: a photo whose only face was theirs no longer
matches the rule, and `--prune` takes it out of the album. Keep the ids in a file
(gitignored — they are instance-specific) and pass `--exclude-file` so unattended
runs honour them too.

Required API key permissions:

| Permission           | Why                                    |
| -------------------- | -------------------------------------- |
| `person.read`        | list people and find the unnamed ones  |
| `album.read`         | find an existing album by name         |
| `album.create`       | create the album on the first run      |
| `albumAsset.create`  | add assets to it                       |
| `albumAsset.delete`  | remove assets with `--prune`           |
| `asset.read`         | read timeline buckets                  |

Without `albumAsset.create` the run stops at the first `PUT` with
`403 Missing required permission`; `--prune` needs `albumAsset.delete`.

#### Usage

```bash
# 1. See what it finds — writes nothing
export IMMICH_URL=https://photos.example.com
export IMMICH_API_KEY=xxxxxxxxxxxxxxxx
python3 album_unnamed_people.py --dry-run

# 2. Create/sync the album (asks for confirmation)
python3 album_unnamed_people.py

# 3. Unattended, and drop assets that stopped matching the rule
python3 album_unnamed_people.py --prune --yes

# 4. Stricter: at least 10 unnamed people, or no named person at all
python3 album_unnamed_people.py --min-unnamed 10 --prune --yes

# 5. Also consider photos owned by other users (partner / shared albums)
python3 album_unnamed_people.py --all-owners --prune --yes

# 6. Only non-hidden people, videos included
python3 album_unnamed_people.py --only-visible --include-videos
```

Flags and environment variables:

| Flag                | Env var          | Meaning                                                   |
| ------------------- | ---------------- | --------------------------------------------------------- |
| `--url URL`         | `IMMICH_URL`     | Immich base URL, e.g. `http://192.168.1.10:2283`          |
| `--api-key «redacted-secret» | `IMMICH_API_KEY` | API key                                                   |
| `--album NAME`      | —                | target album, created if missing (`unknown people`)       |
| `--min-unnamed N`   | —                | keep assets with at least N unnamed people (default `6`; `0` disables this branch) |
| `--require-named`   | —                | drop the "no named person" branch                          |
| `--all`             | —                | ignore the rule: every asset with any unnamed person       |
| `--all-owners`      | —                | also consider assets owned by other users (default: own assets only) |
| `--exclude-person ID` | —              | ignore this person id in the rule; repeatable, comma-separated list ok |
| `--exclude-file PATH` | —              | file of person ids to ignore, one per line (`#` comments)   |
| `--include-archived` | —                | also consider archived assets (default: skipped)            |
| `--prune`           | —                | remove album assets that no longer match the rule          |
| `--only-visible`    | —                | skip people hidden in the People page (junk clusters)     |
| `--include-videos`  | —                | also add videos, not only photos                          |
| `--include-hidden`  | —                | no-op, kept for compatibility — hidden people are included by default |
| `--threads N`       | —                | parallel requests (default `8`)                           |
| `--limit N`         | —                | use at most N unnamed people (trial run; refused with `--prune`) |
| `--top N`           | —                | list the N biggest unnamed clusters in the selection (default `15`) |
| `--dry-run`         | —                | report only, write nothing                                |
| `--yes` / `-y`      | —                | skip the confirmation prompt                              |
| `--quiet` / `-q`    | —                | summary lines only                                        |

#### Example output

```
Immich API : https://photos.example.com/api
People visible to this key: 617  |  unnamed: 477 (hidden: 476)  |  used: 477
  scanned 617/617 people
Owner filter: only assets owned by Виталик (395840dc); 369 asset(s) owned by other users skipped -- add --all-owners to include them
Archived: 17 asset(s) skipped -- archived photos stay out of the album; add --include-archived to include them
Rule: unnamed >= 6 OR no named person on the photo
Assets with an unnamed person: 1234  ->  selected: 558
  kept by rule: 93 with 6+ unnamed, 465 with no named person
  4 video(s) skipped -- add --include-videos to include them
Biggest unnamed clusters in the selection (top 15):
      34 assets  46fb51f4 (hidden)
      30 assets  aac15f59 (hidden)
Album: 'unknown people' (3c312a8e-15fc-4443-ad2f-0f61d24e36cc)
Album now holds 0 asset(s); 0 of them no longer match
To add: 606, to remove: 0
Done: 606 added, 0 already there, 0 rejected, 0 removed. Album 'unknown people' now holds 606 asset(s).
```

#### Notes and caveats

- **Archived and trashed assets never enter.** Archived (`visibility ==
  "archive"`) are filtered by default, trashed assets never come back from the
  timeline buckets at all. `--prune` removes archived entries that were added
  before you archived them.
- **Manual removals do not stick by themselves.** The script has no memory of
  what you deleted by hand: the next run adds every matching asset that is not in
  the album, so photos you removed one by one come back. To keep a whole cluster
  out, use `--exclude-person` / `--exclude-file`; to remove stale entries, run
  with `--prune`.
- **Idempotent.** Re-running only adds what is missing; assets already in the
  album come back as `duplicate` and are counted separately, not as errors.
- **Own assets only, by default.** A foreign asset can be added to your album
  (Immich v3.4.0+ allows it) but you cannot tag, date, archive or edit it —
  asset metadata is owner-only. Hence the filter; `--all-owners` overrides it.
- **`--prune` keeps the album honest.** Naming a person (or hiding a cluster)
  changes what the rule selects, but Immich does not remove anything by itself.
  `--prune` deletes the stale album entries (`DELETE /api/albums/{id}/assets`);
  without it the album only grows.
- **`--prune` cannot be combined with `--limit`** — a partial scan would remove
  assets a full run would keep.
- **Hidden people are included by default.** Hiding a person in the People page
  is how you mark a cluster as junk (background faces, animals, posters); on a
  real library they outnumber the visible unnamed ones ~8:1 (476 vs 1 on a
  12k-asset library). Add `--only-visible` to restrict the run to people that
  are not hidden.
- **Named means non-empty name**, hidden or not: a named person on the photo
  counts against the "no named person" branch even if that person is hidden.
- **Assets owned by another user are rejected** (`no_permission`) unless they
  reach this account through partner sharing or an album shared with it — Immich
  requires `AssetShare` on every asset added to an album. The script reports
  those instead of failing the whole run.
- Face clusters only exist for assets where facial recognition has run; assets
  with recognition disabled never appear here.
- Exit codes: `0` success, `1` aborted by the user, `130` interrupted.

### `unstack_all_photos.py`

Deletes (unstacks) **every** stack in the library.

Stacking groups related photos (RAW+JPEG, bursts, edits) under one tile in the
timeline. Unstacking removes only that grouping — **no photos, videos, albums,
tags or metadata are deleted**. The assets become individual items in the
timeline again.

Required API key permissions:

| Permission    | Why                        |
| ------------- | -------------------------- |
| `asset.read`  | list stacks and their size |
| `stack.delete`| remove the stacks          |

#### Usage

```bash
# 1. Try it first — lists every stack, deletes nothing
export IMMICH_URL=https://photos.example.com
export IMMICH_API_KEY=xxxxxxxxxxxxxxxx
python3 unstack_all_photos.py --dry-run

# 2. Unstack everything (asks for confirmation)
python3 unstack_all_photos.py

# 3. Unattended / scripted
python3 unstack_all_photos.py --yes
```

Flags and environment variables:

| Flag            | Env var          | Meaning                                          |
| --------------- | ---------------- | ------------------------------------------------ |
| `--url URL`     | `IMMICH_URL`     | Immich base URL, e.g. `http://192.168.1.10:2283` |
| `--api-key KEY` | `IMMICH_API_KEY` | API key                                          |
| `--dry-run`     | —                | list stacks, delete nothing                      |
| `--yes` / `-y`  | —                | skip the confirmation prompt                     |
| `--limit N`     | —                | act on at most N stacks (trial run)              |
| `--quiet` / `-q`| —                | summary lines only                               |

`IMMICH_BASE_URL` and `IMMICH_KEY` are accepted as aliases. A trailing `/api`
is optional — the script adds it if missing.

#### Example output

```
Immich API : https://photos.example.com/api
Stacks found: 3  (assets affected: 9)
  6f0c…a41  assets=3     IMG_0421.CR2
  a3d1…90b  assets=4     IMG_0433.JPG
  c77e…2f5  assets=2     PXL_20250601_101112.jpg

This deletes the stacks listed above. The photos themselves are NOT deleted --
they only lose their stack grouping.
Type 'yes' to unstack 3 stack(s): yes
  deleted 3/3
Done: 3 stack(s) removed. Stacks remaining on server: 0
```

#### Notes and caveats

- **No undo.** Immich has no "restore stacks" action. If the stacking job is
  enabled, re-running it rebuilds stacks from your stacking settings, but that
  is a fresh result, not the previous grouping.
- Deletion is batched (100 stacks per request) and verified by re-reading
  `/api/stacks` afterwards.
- Immich may also stack automatically on upload; check
  **Administration → Settings → Features → Stacking** if stacks reappear.
- Exit codes: `0` success, `1` aborted by the user, `130` interrupted.

## Contributing

New helpers are welcome. Keep them self-contained: stdlib-only, no embedded
credentials, flags/env for configuration, a `--dry-run` for anything
destructive.
