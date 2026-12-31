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
