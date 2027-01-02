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

Collects every asset that contains an **unnamed person** into one album
(default name: `unknown people`), so the faces can be reviewed and named in one
place instead of hunting them in the People page.

Immich's face recognition creates a person record for every face cluster it
cannot match; until you type a name into it, it stays an empty tile. This script
lists those people (`GET /api/people`), collects the assets each of them appears
on (timeline buckets per person — exact, unlike `/search/metadata` totals), and
appends them to the album. **Nothing is modified on the assets, faces or
people** — only album membership.

Required API key permissions:

| Permission          | Why                                    |
| ------------------- | -------------------------------------- |
| `person.read`       | list people and find the unnamed ones  |
| `album.read`        | find an existing album by name         |
| `album.create`      | create the album on the first run      |
| `albumAsset.create` | add assets to it                       |
| `asset.read`        | read timeline buckets                  |

Without `albumAsset.create` the run stops at the first `PUT` with
`403 Missing required permission`.

#### Usage

```bash
# 1. See what it finds — writes nothing
export IMMICH_URL=https://photos.example.com
export IMMICH_API_KEY=xxxxxxxxxxxxxxxx
python3 album_unnamed_people.py --dry-run

# 2. Create/append the album (asks for confirmation)
python3 album_unnamed_people.py

# 3. Unattended
python3 album_unnamed_people.py --yes

# 4. Visible (non-hidden) people only, videos included
python3 album_unnamed_people.py --only-visible --include-videos
```

Flags and environment variables:

| Flag                | Env var          | Meaning                                                   |
| ------------------- | ---------------- | --------------------------------------------------------- |
| `--url URL`         | `IMMICH_URL`     | Immich base URL, e.g. `http://192.168.1.10:2283`          |
| `--api-key «redacted-secret` | `IMMICH_API_KEY` | API key                                                   |
| `--album NAME`      | —                | target album, created if missing (`unknown people`)       |
| `--only-visible`    | —                | skip people hidden in the People page (junk clusters)     |
| `--include-videos`  | —                | also add videos, not only photos                          |
| `--include-hidden`  | —                | no-op, kept for compatibility — hidden people are included by default |
| `--threads N`       | —                | parallel requests (default `8`)                           |
| `--limit N`         | —                | use at most N unnamed people (trial run)                  |
| `--top N`           | —                | list the N biggest unnamed clusters (default `15`)        |
| `--dry-run`         | —                | report only, write nothing                                |
| `--yes` / `-y`      | —                | skip the confirmation prompt                              |
| `--quiet` / `-q`    | —                | summary lines only                                        |

#### Example output

```
Immich API : https://photos.example.com/api
People visible to this key: 618  |  unnamed: 481 (hidden: 427)  |  used: 481
  scanned 481/481 unnamed people
Assets found: 1691  (photos: 1685, videos: 6)  ->  selected: 1685
  1 video(s) skipped -- add --include-videos to include them
Biggest unnamed clusters (top 15):
      39 assets  e762f0f7
      24 assets  aa22d831
Album: 'unknown people' (3c312a8e-15fc-4443-ad2f-0f61d24e36cc)
Done: 1685 added, 0 already in the album, 0 rejected. Album 'unknown people' now holds 1685 asset(s).
```

#### Notes and caveats

- **Idempotent.** Re-running only adds what is missing; assets already in the
  album come back as `duplicate` and are counted separately, not as errors.
- **Hidden people are included by default.** Hiding a person in the People page
  is how you mark a cluster as junk (background faces, animals, posters); on a
  real library they outnumber the visible unnamed ones ~8:1 (476 vs 1 on a
  12k-asset library), so the album mostly holds those. Add `--only-visible` to
  restrict the run to people that are not hidden.
- **The album only grows.** Naming a person does not remove their photos from
  the album on a later run — the script never deletes. Clean up by hand
  (open the album, select, *Remove from album* — the assets stay in the library).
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
