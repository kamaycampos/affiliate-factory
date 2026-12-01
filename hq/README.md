# Factory HQ

Every affiliate's factory runs here, on one server we own (Railway project `factory-hq`, service `hq`,
volume `/data`). GitHub only hosts this kit's code. Decided by Kamay on 30 Nov 2026, after GitHub
suspended the first member's account (its terms forbid Actions as a server or a file host).

## What it replaces
| Was on GitHub | On Factory HQ |
|---|---|
| Actions (the workflows in `.github/workflows/`) | `runner.py` runs the same files, read from each member's main at every trigger: schedule, by hand, on push |
| The `pulse` heartbeat | HQ's own clock (on time, every minute); `pulse.yml` is skipped |
| Releases `sources` / `media` / `state` | Files on the volume, public at `/s/<member>/<tag>/<file>`. `sources` (Kevin's episodes + transcripts) is ONE store shared by every member |
| Pages (`docs/`) | `/p/<member>/` serves `docs/` of their main |
| Repository + secrets + variables | A private git remote `/git/<member>.git` (password = their token), keys and settings in `member.json` |
| Issues (queue alarms) | `issues.json`, shown in their panel |
| `gh` | `hq/bin/gh` answers the commands the kit uses |

Two lanes: **heavy** jobs (factory, stories, TikTok stats, plan merges) run one at a time and own `/tmp`;
**light** jobs (posting, cadence, updates, key checks) run four at a time, each with its own temp folder.

## Kamay's commands (on the Mac, in this kit)
```
python3 hq/admin.py add <member> "<Their Name>"   # new affiliate -> Desktop folder with the 2 files to send
python3 hq/admin.py list                          # every factory: keys, last runs, failures, disk
python3 hq/admin.py runs <member> / log <member> <run-id> / run <member> <job>
python3 hq/admin.py pause <member> / resume <member>
```
The admin token is in `~/Kamay/private/factory_hq.json`. Redeploy after a change to `hq/`: `railway up --ci`
from this folder (linked to `factory-hq` / `hq`).

## A member's side
The setup file has them put `MY_FACTORY_PASS.txt` in their folder; their Claude runs
`curl -fsSL <hq>/client.py -o hq_client.py && python3 hq_client.py setup MY_FACTORY_PASS.txt`, which saves
the token in `~/.factory-hq/` and clones their factory. From then on `hq/bin/gh` and `hq/client.py` reach HQ.

## Limits (30 Nov 2026)
Railway Hobby: 8 vCPU, 8 GB RAM, **4.8 GB volume**. A 4K episode is 1-2 GB, so the shared stock is capped by
the HQ-wide default `STOCK_MAX` / `STOCK_TARGET` in `/data/hq.json` (`default_vars`) until the volume grows.
Posted clips leave the store after 14 days (`runner.prune`).
