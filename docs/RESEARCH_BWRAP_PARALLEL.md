# Research: Parallel Dota 2 Dedicated Bot Matches via Bubblewrap

**Author:** research subagent `bwrap-research`
**Date:** 2026-05-30
**Status:** DESIGN / RESEARCH ONLY. Nothing in this document was executed. No
dota/steam/bwrap/sandbox process was launched; no ports were bound; the live match
was not touched. Implement next session.

---

## 0. TL;DR

Running **3-4 simultaneous** headless `-dedicated` bot matches on **one** Steam account
on this host is **feasible**, with one decision that dominates the plan: **which launch
path you parallelize on.**

- **Today's path is Path A** (`run_match.sh` -> `/usr/bin/steam -applaunch 570
  -dedicated ...`). Path A is **the hard one to parallelize** on one account, because
  every instance is brokered by the **one** running Steam client: shared
  `/tmp/source_engine_*.lock`, shared Steam IPC pipe, one app-launch handshake at a
  time, and Steam's grab of the default `27015/27005` range. Path A realistically caps
  around **~3** with lockfile/clientport juggling.
- **The clean path to 3-4x is Path B** (steamless: run `dota2` directly with a
  stub/`gbe_fork` `libsteam_api.so`, per `docs/STEAMLESS_DOTA_RECIPE.md`). Path B removes
  the single-Steam-client broker, so the only remaining contention is **local resource
  isolation** (ports + writable dirs + CPU) - exactly what bwrap is for. **bwrap
  multi-instance is the Path-B companion**, not a Path-A retrofit.
- **dotaservice (the canonical multi-instance Dota RL project) proves the pattern:** one
  dedicated server per **network namespace / container**, each reusing the **same
  constant ports** (`12120/12121` worldstate, `+clientport 27006`). That gives us a
  simpler architecture than per-port-offsetting (see Section 4, Architecture B).
- **Biggest blocker:** Path B is not yet validated on this host. Two prerequisites:
  (1) the **AppArmor `userns` restriction** must be relaxed for `bwrap`
  (KNOWN_FAILURES #2 / recipe step 1); (2) **steamless open-question #4** - does
  `dota2 -dedicated` even need `SteamAPI_Init`? If an empty stub `libsteam_api.so` boots
  a bot match, we skip gbe_fork entirely and Path B becomes trivial. **Validate that
  first; it can collapse most of this plan into a one-liner.**
- **Throughput ceiling is CPU, not RAM.** 32 logical cores / ~62 GB (43 GB free). Each
  `-dedicated` dota2 is RSS ~**5.8 GB** here (KNOWN_FAILURES: the "250 MB" dream is FALSE
  on this install). So 4 instances ~= 23 GB RAM (fits); the binding constraint is cores +
  sim tick health.
- **Estimated effort:** ~1 day once Path B is unblocked. The bwrap wrapper + swarm
  supervisor are mechanical; risk is the first multi-instance boot (port/dir collisions,
  1-2 iterations) plus the one-time AppArmor host change.

---

## 1. Ground truth confirmed on this host (read-only recon, this session)

| Fact | Value | How confirmed |
|---|---|---|
| CPU | 32 logical cores | `nproc` -> 32 |
| RAM | ~62 GB total, ~43 GB available | `free -g` |
| bwrap | `/usr/bin/bwrap` **v0.8.0** | `bwrap --version` |
| Dota install (shared, large) | `${HOME}/.local/share/Steam/steamapps/common/dota 2 beta` (via `dota-link`) | `readlink -f dota-link` |
| Dota binary + libs | `game/bin/linuxsteamrt64/dota2` (154 KB launcher) + `libengine2.so`, `libsteam_api.so` (381 KB), `steam_appid.txt`=570 | `ls` |
| Per-instance RSS | **~5.8 GB** per `-dedicated` dota2 (NOT 250 MB) | KNOWN_FAILURES, validated 2026-05-30 |
| Live-match ports IN USE right now | **12120** (botworldstate radiant), **12121** (dire), **27015** (hostport), **27005** (clientport) | `ss -ltn` (read-only) |
| Game content `cfg/`, `scripts/` | present; `dota/` content dir is the write root | `ls` |
| Current launch path | **Path A** - Steam `-applaunch 570 -dedicated` | `harness/run_match.sh` |

The live `ss` output is empirical proof of the port families a single instance occupies
(Section 4). The 5.8 GB RSS figure drives the CPU/RAM budget (Section 6) and corrects the
recipe's optimistic "250 MB."

---

## 2. Per-instance isolation: private vs shared

### 2.1 SHARED, read-only (mount once, all instances)
- The entire Dota content tree `~/.local/share/Steam/steamapps/common/dota 2 beta/`
  (tens of GB: vpks, `dota2`, all `lib*.so`, steamrt64 runtime). Nothing here is written
  during a match once the writable bits below are redirected. Bind **read-only**.
- The steamless stub (Path B): replacement `libsteam_api.so` + `steam_settings/` staged
  under `tools/gbefork/stage/`. Read-only.
- The Steam Linux Runtime *sniper* tree (`SteamLinuxRuntime_sniper`) - still required by
  `dota.sh` (recipe R6). Read-only, shared.

### 2.2 PRIVATE, writable per instance (the collision sources)
| Private path | Why per-instance | Failure if shared |
|---|---|---|
| `HOME` | Steam/Source write config, userdata, `GSE Saves`, lockfiles | boot hang / config race |
| `/tmp` (esp. `/tmp/source_engine_*.lock`) | Source engine lockfile is process-exclusive | **2nd instance refuses to boot** (the Path-A ceiling) |
| Replay output dir (`dota/replays` write path) | `tv_autorecord` writes `auto-*.dem` named by timestamp; two sims in the same second collide | truncated/overwritten `.dem` |
| `dota/cfg` write layer | server writes `*.vcfg`; the `USRLOCAL` warnings write here | cross-talk between matches |
| Per-match logs | already per-match by MATCH_ID; keep per-instance | mixed logs |
| `steam_settings/` + `GSE Saves` (Path B) | gbe_fork writes saves relative to cwd | save collision |
| `PRESSURE_VESSEL_VARIABLE_DIR` (Path B sniper cache) | pressure-vessel unpacks chroot per instance | 4 instances serialize on one cache (recipe open-Q #5) |

### 2.3 Bind-mount layout (bwrap) - Path B
Bind the giant install **read-only**, overlay **private writable dirs** on the few
subpaths the engine writes. Each instance gets a private `HOME` + a private instance root
under `matches/<id>/`.

```
# Sandbox filesystem for instance i (conceptual):
/                                  bwrap default
  /usr /lib /lib64 /bin /etc       --ro-bind from host (toolchain/libs)
  /proc                            --proc
  /dev                             --dev
  /tmp                             --tmpfs           (PRIVATE)  <- kills source_engine_*.lock race
  $DOTA_INSTALL                    --ro-bind        (SHARED read-only content)
  $DOTA_INSTALL/game/dota/replays  --bind  matches/<id>/replays   (PRIVATE writable)
  $DOTA_INSTALL/game/dota/cfg      --bind  matches/<id>/cfg       (PRIVATE; seed from stock cfg)
  $HOME                            --bind  matches/<id>/home      (PRIVATE writable)
  $SNIPER                          --ro-bind        (SHARED runtime)
  $STAGE                           --ro-bind  tools/gbefork/stage (Path B: stub + steam_settings)
  env PRESSURE_VESSEL_VARIABLE_DIR matches/<id>/pv-var            (PRIVATE)
```

Notes:
- The install path has a **space** ("dota 2 beta"). Always quote; prefer the `dota-link`
  symlink.
- `replays/`/`cfg/` live **inside** the read-only content tree, so `mkdir` a private
  target and bind it **over** that location. Seed `matches/<id>/cfg` from stock cfg first
  (don't bind an empty dir over a populated one).
- Private `HOME` is the single biggest lever: config + userdata + `GSE Saves` + any lock
  land in a per-instance HOME, killing the cross-instance config race in one move.
- **One** `--ro-bind` of the 30+ GB content is shared across all N sandboxes; only the
  small writable overlays are duplicated. No content duplication.
- `run_match.sh` already parameterizes ports via env (`BOTSTATE_RADIANT_PORT` etc.) -
  extend with `INSTANCE_INDEX`/`HOME`.

### 2.4 Why this is harder under Path A (today)
Path A cannot get a private `/tmp/source_engine_*.lock` or escape the single Steam client
without bwrap-wrapping **Steam itself** (messy; Steam expects one user session). That is
why the steamless recipe exists and why SESSION_SUMMARY lists "bwrap multi-instance"
under the **steamless** follow-up. **Treat bwrap parallelism as a Path-B feature.**

---

## 3. The single-Steam-account contention problem

### 3.1 Why it normally bites
A real Dota dedicated server (and srcds generally) wants `steam_api`/`steamclient.so`
and, for Dota, a **Game Coordinator (GC)** connection. Valve ties session/auth to the
logged-in account; multiple processes establishing authenticated GC sessions on the
**same** account contend (one logon kicks another), and public/secure matchmaking needs
VAC + a per-server **GSLT** token. That is the classic "one account, many servers" pain.

### 3.2 Why it does NOT bite this harness (Path B)
The intended parallel path is **steamless + LAN/bot only**:
- The stub/`gbe_fork` `libsteam_api.so` makes `SteamAPI_Init`/`SteamGameServer_Init`
  return success and **never opens an authenticated GC session** (recipe TL;DR / R5).
- We always run `-dedicated -insecure +sv_lan 1` -> no matchmaking, no VAC, no GSLT.
- **No per-account GC session lock** -> N instances do not fight over "the account." The
  account becomes irrelevant; you run N independent local Source 2 servers.
- Contention thus reduces to **local** isolation (ports + dirs + CPU), per Sections 2/4/6.

Nuance from KNOWN_FAILURES: under `-dedicated`, the **client** SteamAPI never initializes
anyway (`[S_API FAIL] ... SteamUtils ... before SteamAPI_Init` spam is **harmless**),
while the **game-server** side initializes via `SteamGameServer_Init`. One more reason
steamless is low-risk: the engine already tolerates a dead client-side Steam.

### 3.3 How other projects do it (cross-reference - VERIFIED from source this session)
- **dotaservice** (`TimZaman/dotaservice`) - the canonical "many parallel Dota bot envs
  for RL" project. **Its actual launch argv**, read verbatim from
  `dotaservice/dotaservice.py` this session:
  ```
  <dota.sh> -botworldstatesocket_threaded
    -botworldstatetosocket_frames <ticks_per_observation>
    -botworldstatetosocket_radiant 12120 -botworldstatetosocket_dire 12121
    -con_logfile scripts/vscripts/bots/console.log -con_timestamp -console -dev
    -insecure -noip -nowatchdog
    +clientport 27006 +dota_1v1_skip_strategy 1 +dota_surrender_on_disconnect 0
    +host_timescale <ts> +hostname dotaservice +sv_cheats 1
    +sv_hibernate_when_empty 0 +tv_delay 0 +tv_enable 1 +tv_title <game_id>
    +tv_autorecord 1 +tv_transmitall 1
    -dedicated -fill_with_bots +map start gamemode <mode> +sv_lan 1
  ```
  **The decisive design fact:** dotaservice does **NOT** offset ports per instance.
  Worldstate ports are hardcoded constants `PORT_WORLDSTATES = {RADIANT: 12120,
  DIRE: 12121}` and `+clientport` is the fixed literal `27006` for **every** game. It
  gets parallelism by **running exactly one DotaService per VM / Docker container** -
  each instance has its **own network namespace**, so 12120/12121/27006 can repeat
  because no two share a netns. Filesystem isolation is a per-`game_id` (UUID) session
  folder. Docs example: `docker run -dp 13337:13337 dotaservice` / `-dp 13338:13337` map
  only the **gRPC** port out; the inner dota ports stay identical. (Sources read this
  session: `dotaservice.py`, `NOTES.md`, `docker/README.md`.)
  - **Most important cross-reference for us:** there are **two parallelism architectures**
    (Section 4): (A) shared host netns + **offset every port per instance**, or
    (B) **per-instance network namespace** (`bwrap --unshare-net`) so we reuse
    dotaservice's exact constant ports unchanged. **B is the dotaservice-proven path** and
    is simpler (no port math; ingester always 12120/12121 inside each sandbox).
  - dotaservice `NOTES.md` states verbatim **"running dota headless only takes up around
    250Mb RAM"** / "a few hundred megs." This **CONTRADICTS our on-host ~5.8 GB RSS**
    (KNOWN_FAILURES). Likely cause: their older/stripped build vs our full
    `pak01_*.vpk` + `libpanorama` paging in. **Budget on the on-host 5.8 GB (Section 6);
    treat 250 MB as not reproduced here.**
  - `NOTES.md` also confirms the `host_timescale` instability already in our
    KNOWN_FAILURES ("sometimes runs 2x faster... related to
    `host_force_frametime_to_equal_tick_interval`").
- **srcds multi-instance** (Source 1/2; Valve wiki + community, verified this session) -
  to run two dedicated servers on one box "the only difference needed is the `-port`
  switch" (`-port 27015`, `-port 27016`). Admins report **never** using `+clientport` to
  *start* a server. Source also has **`-fork <N>`**: spawns N server subprocesses
  auto-incrementing ports from 27015. Only **secure/VAC public** servers need a
  per-server GSLT - irrelevant for our `-insecure +sv_lan 1` bot servers.

### 3.4 `+clientport` / `-port` / `-steamipc` / auth caveats (clarified by source)
- **`-port` / `+hostport` is the real per-server knob, NOT `+clientport`** (srcds admins,
  verified). Under architecture A (shared netns, Section 4), offset `-port`/`+hostport`
  per instance; since our live `ss` shows `27005` bound, offset `+clientport` too to be
  safe.
- **dotaservice keeps `+clientport 27006` constant** and relies on per-container netns
  (architecture B) - confirming `+clientport` only needs to be unique *within* a netns.
- **`-steamipc`** / Steam IPC pipe: under Path B there is no real Steam client IPC, so no
  shared pipe to contend on. Under **Path A** the shared IPC pipe + single Steam client is
  the core reason Path A doesn't scale cleanly.
- **Auth:** none. `-insecure` disables VAC; `+sv_lan 1` keeps it local; no GSLT, no GC.

---

## 4. Port allocation: TWO architectures (pick one)

dotaservice (verified, Section 3.3) proves two ways to run N instances on one box.
**Architecture B is the recommended default** - it is what dotaservice ships and it
eliminates all port arithmetic.

### Architecture B (RECOMMENDED): per-instance network namespace
Give each bwrap sandbox **its own network stack** (`--unshare-net`). Each instance is
then free to bind the **same constant ports** dotaservice uses - `12120/12121`
(worldstate), `27006` (`+clientport`), default hostport - because no two sandboxes share
a netns. The ingester always connects to `12120/12121`, identical per instance.
- **Pro:** zero port math; matches dotaservice 1:1; cannot collide with the live match or
  between instances.
- **Caveat:** with `--unshare-net`, `127.0.0.1:12120` is private to that netns, so each
  instance's ingester must run **inside the same netns** as its dota (launch the ingester
  as a child within the same bwrap, or `nsenter` in). bwrap configures loopback in the new
  netns automatically; verify next session with
  `bwrap --unshare-net -- python -c "import socket;socket.socket().bind(('127.0.0.1',12120))"`.

### Architecture A (fallback): shared host netns + offset every port
If running the ingester inside each sandbox is inconvenient, share the host netns and
**offset all ports per instance**. The first four families are **confirmed live** by `ss`
on the running match; `tv_port` reserved defensively. Use a swarm-wide `BASE_OFFSET` to
clear the live match; step by instance index `i = 0..N-1`.

| Port family | Flag | Base | Formula | i0 | i1 | i2 | i3 |
|---|---|---|---|---|---|---|---|
| Game / host (source) | `-port` / `+hostport` | 27015 | `27015 + OFF + i` | 27015 | 27016 | 27017 | 27018 |
| Client (steam) | `+clientport` | 27005 | `27005 + OFF + i` | 27005 | 27006 | 27007 | 27008 |
| Bot world state - radiant | `-botworldstatetosocket_radiant` | 12120 | `12120 + OFF + 2*i` | 12120 | 12122 | 12124 | 12126 |
| Bot world state - dire | `-botworldstatetosocket_dire` | 12121 | `12121 + OFF + 2*i` | 12121 | 12123 | 12125 | 12127 |
| SourceTV (reserve) | `+tv_port` | 27115 | `27115 + OFF + i` | 27115 | 27116 | 27117 | 27118 |

Architecture-A caveats:
- **botworldstate uses TWO ports per match** (radiant + dire - live `ss` shows both 12120
  and 12121). Step by **2** per instance so families never overlap.
- **`-port`/`+hostport` is the load-bearing per-server knob** (srcds admins, Section 3.4),
  not `+clientport`; offset both since `27005` is currently bound.
- **i0 collides with the live match** (27015/27005/12120/12121 taken right now). Set
  `BASE_OFFSET` (e.g. 20) so nothing touches the running game, OR run after it ends.
- botworldstate binds **127.0.0.1** (per `ss`) - no off-box conflict, but unique per
  instance within the shared netns.
- Keep families in **disjoint numeric ranges** so `+i` cannot overlap two families.
- **Pre-flight every chosen port with `ss -ltn` (binds nothing); abort if occupied.**

> The Section 8 launch sketch implements **Architecture A** (offset ports, shared netns,
> ingester outside the sandbox) as the smaller delta to the existing `run_match.sh`.
> Switching to B = add `--unshare-net`, drop the offsets, move the ingester inside.

---

## 5. AppArmor requirement (delta vs STEAMLESS recipe)

bwrap needs `CLONE_NEWUSER` (unprivileged user namespaces). On this host (Ubuntu 24.04+,
kernel 6.x) that is gated by `kernel.apparmor_restrict_unprivileged_userns=1`. Without the
carve-out, bwrap (and the sniper runtime's `srt-bwrap`) fails with **"setting up uid map:
Permission denied"** - exactly KNOWN_FAILURES #2, and the reason `run_match.sh` currently
goes *through* Steam (whose AppArmor profile already grants `userns`).

The recipe's **step 1** already covers this; the **delta** for our own non-Steam `bwrap`
invocation is to grant `userns` to the **exact binary confirmed on this host
(`/usr/bin/bwrap`)** rather than relying only on Steam's profile.

**Recommended (named profile - minimal, auditable).** Prefer Ubuntu's shipped
`bwrap-userns-restrict` profile if present (recipe step 1):
```
sudo install -m 0644 \
  /usr/share/apparmor/extra-profiles/bwrap-userns-restrict \
  /etc/apparmor.d/bwrap-userns-restrict
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```
If not packaged on this point release, install a tiny explicit profile:
```
# /etc/apparmor.d/bwrap-dota   (root to install + reload)
abi <abi/4.0>,
include <tunables/global>
profile bwrap-dota /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap-dota>
}
```
```
sudo apparmor_parser -r /etc/apparmor.d/bwrap-dota
```

**Why not the sysctl knob** (`sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`):
it drops the restriction **host-wide**, weakening every other process's sandbox on a
shared box. Use only as a temporary, boot-transient fallback if you cannot get root to
install a profile.

Verification (does NOT launch dota):
```
bwrap --ro-bind /usr /usr --proc /proc --dev /dev --unshare-all /bin/true && echo USERNS_OK
```

---

## 6. CPU / RAM budget for 4 concurrent Source 2 sims

- **RAM (not the constraint):** ~5.8 GB RSS per `-dedicated` dota2 (KNOWN_FAILURES,
  measured on this exact install - `-dedicated` does NOT strip pak01/libpanorama). 4 sims
  ~= **23 GB**; host has ~43 GB free. Comfortable. If you also keep the Path-A live match
  up (~29 GB for 5 sims) you are near the edge; prefer running the swarm when the manual
  match is down.
- **CPU (the constraint):** Source 2 dedicated bot sim is CPU-heavy; SESSION_SUMMARY +
  KNOWN_FAILURES warn tick rate / determinism degrade under load and at
  `host_timescale > 4`. On 32 logical cores, budget **~6 cores per sim** (4x6 = 24,
  leaving 8 for ingesters + OS). Pin with `taskset`/cgroup; keep `+host_timescale 2`
  (stable) unless a higher value is re-validated. Watch sim-time slippage in the
  world-state stream as the load signal.
- **Disk/IO:** 4 ingesters writing JSONL (late-game frames can be 400+ MB/match per
  KNOWN_FAILURES) + 4 `.dem` recordings. All under `${AEGIS_ROOT}/` (sda5, ~199 GB
  free); nightly `prune.sh` bounds it. Not a near-term constraint.

Net: **4x is within budget on this host**, CPU-bound, ideally with the live manual match
not running concurrently.

---

## 7. Pitfalls (ordered: most likely to bite first)

1. **You parallelize the wrong path.** bwrap multi-instance is a **Path-B (steamless)**
   feature. Running N Steam `-applaunch` (Path A) in parallel hits the single Steam
   client + shared `/tmp/source_engine_*.lock` ceiling (~3, painful). Do Path B.
2. **AppArmor userns denial.** Without the `bwrap` profile, neither our bwrap nor the
   sniper `srt-bwrap` can create the user namespace. Install the profile **first**
   (KNOWN_FAILURES #2; Section 5).
3. **Steamless not yet validated (open-question #4).** Before building the swarm, test
   whether `dota2 -dedicated` even needs `SteamAPI_Init`: a no-symbol stub
   `libsteam_api.so` (recipe open-Q #4). If a bot match boots, **skip gbe_fork entirely**
   - Path B becomes "stub + apparmor + direct exec," and most ToS risk evaporates.
4. **Port collision with the LIVE match and between instances** (Architecture A). i0
   reuses 27015/27005/12120/12121 (proven by `ss`). Set `BASE_OFFSET`, pre-flight every
   port with `ss -ltn`, remember botworldstate is **two** ports stepped by 2. Architecture
   B sidesteps this entirely (`--unshare-net`).
5. **Shared `/tmp` engine lockfile.** `/tmp/source_engine_*.lock` is the classic
   second-instance killer. Give each sandbox `--tmpfs /tmp` (Section 2.3).
6. **Replay filename / dir collision -> truncated `.dem`.** `tv_autorecord` names by
   timestamp; two sims in the same second clobber. Bind a private `matches/<id>/replays`
   over the engine's replay path. (Note: replays already truncate at SIGTERM -
   KNOWN_FAILURES - so parallelism multiplies *throughput* of the same partial captures
   until matches play to natural end; it does not fix winner/KDA.)
7. **Steam config / HOME race.** Concurrent writes to one `HOME`/`config` hang boots.
   Private `HOME` per instance (Section 2.2).
8. **pressure-vessel sniper cache contention.** 4 parallel `_v2-entry-point`s may
   serialize on one unpack cache; set `PRESSURE_VESSEL_VARIABLE_DIR` per instance (recipe
   open-Q #5).
9. **Single-GC-connection limit - N/A by design.** The stub short-circuits GC, so there is
   no shared GC connection to exhaust. Do **not** "fix" this by enabling a real GC path;
   that reintroduces single-account contention (Section 3.1).
10. **CPU oversubscription / tick decay.** Cap each sim (`taskset` ~6 cores); keep
    `host_timescale 2`; watch world-state sim-time slippage (Section 6).
11. **Quoting the install path.** "dota 2 beta" has a space; unquoted bind/cd silently
    breaks. Drive via `dota-link`, quote everything.
12. **Signal/reaping.** Use `--unshare-pid --die-with-parent` so killing the swarm
    supervisor reaps every dedicated server; otherwise orphaned servers keep ports bound.
    (`run_match.sh`'s existing `pgrep -x dota2` PID-discovery becomes ambiguous with N
    instances - rely on bwrap PID-namespacing + recorded PIDs.)
13. **botworldstate 64KB writer bug is per-instance, unchanged.** Each sim still hits the
    ~64KB-frame mis-framing at game_time ~240-270s (KNOWN_FAILURES). Parallelism
    multiplies partial captures; it does not fix the producer bug.

---

## 8. Parameterized launch sketch (bash - NOT executed)

> Design sketch for next session. Do **not** run while the live match is up, and only
> after Section 3 (steamless open-Q #4) and Section 5 (AppArmor) are satisfied. Two files:
> a per-instance `run_match_bwrap.sh` and a `run_swarm.sh` supervisor. Bot-match cvar
> spellings are copied from the **validated** `run_match.sh`; the bwrap/port wrapping is
> the new part. This sketch implements **Architecture A** (offset ports).

### 8.1 `harness/run_match_bwrap.sh` (one isolated, steamless instance)
```bash
#!/usr/bin/env bash
# run_match_bwrap.sh -- ONE headless Dota dedicated bot match, isolated via bwrap (Path B).
# DESIGN SKETCH. Prereqs: AppArmor bwrap userns profile (Section 5); steamless stub staged
# (docs/STEAMLESS_DOTA_RECIPE.md). NOT executed.
set -euo pipefail

AEGIS_ROOT="${AEGIS_ROOT:-${AEGIS_ROOT}}"
DOTA_INSTALL="$(readlink -f "$AEGIS_ROOT/dota-link")"     # .../common/dota 2 beta
SNIPER="${SNIPER:-${HOME}/.local/share/Steam/steamapps/common/SteamLinuxRuntime_sniper}"
STAGE="${STAGE:-$AEGIS_ROOT/tools/gbefork/stage}"         # libsteam_api.so + steam_settings/  (Path B)

INSTANCE_INDEX="${INSTANCE_INDEX:?set INSTANCE_INDEX=0..N-1}"
BASE_OFFSET="${BASE_OFFSET:-20}"                          # clear the live match; tune via ss -ltn
i=$INSTANCE_INDEX
HOSTPORT=$(( 27015 + BASE_OFFSET + i ))
CLIENTPORT=$(( 27005 + BASE_OFFSET + i ))
BWS_RAD=$(( 12120 + BASE_OFFSET + 2*i ))
BWS_DIRE=$(( 12121 + BASE_OFFSET + 2*i ))
TV_PORT=$(( 27115 + BASE_OFFSET + i ))
GAMEMODE="${GAMEMODE:-1}" ; TIMESCALE="${TIMESCALE:-2}"

MATCH_ID="${MATCH_ID:-$(date -u +%Y%m%dT%H%M%SZ)_i${i}}"
MATCH_DIR="$AEGIS_ROOT/matches/$MATCH_ID"
INST_HOME="$MATCH_DIR/home" ; INST_REPLAYS="$MATCH_DIR/replays"
INST_CFG="$MATCH_DIR/cfg"   ; INST_LOGS="$MATCH_DIR/logs"
PV_VAR="$MATCH_DIR/pv-var"
mkdir -p "$INST_HOME" "$INST_REPLAYS" "$INST_CFG" "$INST_LOGS" "$PV_VAR"
cp -an "$DOTA_INSTALL/game/dota/cfg/." "$INST_CFG/" 2>/dev/null || true   # seed stock cfg

# pre-flight: refuse to clobber a bound port (binds nothing)
for p in "$HOSTPORT" "$CLIENTPORT" "$BWS_RAD" "$BWS_DIRE" "$TV_PORT"; do
  if ss -ltn "( sport = :$p )" | grep -q ":$p"; then
    echo "FATAL: port $p already in use; bump BASE_OFFSET" >&2; exit 1
  fi
done

exec bwrap \
  --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
  --ro-bind /etc /etc \
  --proc /proc --dev /dev --tmpfs /tmp \
  --ro-bind "$DOTA_INSTALL" "$DOTA_INSTALL" \
  --ro-bind "$SNIPER" "$SNIPER" \
  --ro-bind "$STAGE" "$STAGE" \
  --bind "$INST_HOME"    "$HOME" \
  --bind "$INST_REPLAYS" "$DOTA_INSTALL/game/dota/replays" \
  --bind "$INST_CFG"     "$DOTA_INSTALL/game/dota/cfg" \
  --bind "$INST_LOGS"    "$INST_LOGS" \
  --unshare-user --unshare-pid --unshare-ipc --unshare-uts --die-with-parent \
  --setenv LD_PRELOAD "$STAGE/libsteam_api.so" \
  --setenv PRESSURE_VESSEL_VARIABLE_DIR "$PV_VAR" \
  --setenv SteamAppId 570 --setenv SteamGameId 570 --setenv HOME "$HOME" \
  --chdir "$STAGE" \
  -- "$SNIPER/_v2-entry-point" --verb=waitforexitandrun -- \
     "$DOTA_INSTALL/game/dota.sh" \
       -dedicated -insecure -nowatchdog -console -condebug -dev \
       +sv_lan 1 +sv_cheats 1 +sv_hibernate_when_empty 0 \
       +dota_bot_practice_script bots \
       +dota_bot_practice_difficulty 4 \
       +dota_bot_practice_gamemode "$GAMEMODE" \
       +dota_bot_practice_team 0 +dota_bot_practice_start 1 \
       +dota_quit_after_game 0 +dota_surrender_on_disconnect 0 \
       +dota_bot_allow_human_control 0 \
       +dota_wait_for_players_to_load_timeout 30 \
       +host_timescale "$TIMESCALE" \
       +tv_enable 1 +tv_autorecord 1 +tv_port "$TV_PORT" \
       +clientport "$CLIENTPORT" +hostport "$HOSTPORT" \
       +map start gamemode "$GAMEMODE" \
       -fill_with_bots \
       -botworldstatesocket_threaded \
       -botworldstatetosocket_frames 5 \
       -botworldstatetosocket_radiant "$BWS_RAD" \
       -botworldstatetosocket_dire    "$BWS_DIRE" \
  > "$INST_LOGS/run.log" 2>&1
```

### 8.2 `harness/run_swarm.sh` (N instances + per-instance capture)
```bash
#!/usr/bin/env bash
# run_swarm.sh -- launch N isolated matches + a botstate ingester each. DESIGN SKETCH.
set -euo pipefail
AEGIS_ROOT="${AEGIS_ROOT:-${AEGIS_ROOT}}"
N="${N:-4}" ; BASE_OFFSET="${BASE_OFFSET:-20}" ; CPUS_PER="${CPUS_PER:-6}"
INGESTER_PY="${INGESTER_PY:-$AEGIS_ROOT/.venv-botstate/bin/python}"
pids=()
for idx in $(seq 0 $((N-1))); do
  rad=$(( 12120 + BASE_OFFSET + 2*idx )) ; dire=$(( 12121 + BASE_OFFSET + 2*idx ))
  lo=$(( idx * CPUS_PER )) ; hi=$(( lo + CPUS_PER - 1 ))
  mid="$(date -u +%Y%m%dT%H%M%SZ)_i${idx}"
  MATCH_ID="$mid" INSTANCE_INDEX="$idx" BASE_OFFSET="$BASE_OFFSET" \
    taskset -c "${lo}-${hi}" "$AEGIS_ROOT/harness/run_match_bwrap.sh" &
  pids+=($!)
  # ingester waits for the sockets then drains them (own venv/ports):
  PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python "$INGESTER_PY" \
    "$AEGIS_ROOT/harness/botworldstate_ingester.py" \
    --output "$AEGIS_ROOT/matches/botstate/${mid}.jsonl" \
    --radiant-port "$rad" --dire-port "$dire" \
    > "$AEGIS_ROOT/logs/match-${mid}.ingester.log" 2>&1 &
  pids+=($!)
  sleep 8   # stagger boots: avoid thundering-herd on sniper-cache / cfg init
done
trap 'kill "${pids[@]}" 2>/dev/null' INT TERM
wait
```

Design choices baked in: `--die-with-parent`+`--unshare-pid` for clean reaping
(pitfall #12); `taskset` core-pinning (pitfall #10, Section 6); `BASE_OFFSET` to clear the
live match and a single retune knob (pitfall #4); private `HOME`/`tmp`/`replays`/`cfg`/
`pv-var` per instance (pitfalls #5-8); botworldstate stepped by 2 (pitfall #4).

---

## 9. Validation checklist (next session, when EXECUTE is authorized)
1. **Answer steamless open-Q #4 first** (recipe): no-symbol stub `libsteam_api.so`, single
   instance, no bwrap, no swarm - does a bot match boot + stream frames? If yes, drop
   gbe_fork from the plan.
2. Install + reload the `bwrap` AppArmor profile; confirm with the `bwrap ... /bin/true`
   probe (Section 5).
3. Confirm the live match is **down**, OR set `BASE_OFFSET` so all port families are free
   (`ss -ltn`). (Architecture B avoids this entirely.)
4. Launch **N=2** via `run_swarm.sh`; confirm 2 distinct botstate streams (4 distinct
   ports under A), 2 independent non-empty `.dem`, and each instance's lock/config under
   its private HOME/tmp (no shared `/tmp/source_engine_*.lock`).
5. Scale to N=4; record per-sim CPU% and RSS; watch world-state sim-time under load.
6. Update Section 6 budget with observed numbers; note any new gotcha in
   `KNOWN_FAILURES.md`.

---

## 10. Sources

> Source extraction succeeded this session for dotaservice's argv (read from
> `dotaservice.py`) and srcds practice (Valve wiki + community). URLs below are canonical;
> all argv/port claims above are quoted from those reads, cross-referenced with on-host
> ground truth (Section 1).

- **dotaservice** - `https://github.com/TimZaman/dotaservice`
  - `dotaservice/dotaservice.py` - the exact launch argv (Section 3.3); ports are the
    constants `PORT_WORLDSTATES = {RADIANT: 12120, DIRE: 12121}` and `+clientport 27006`.
  - `NOTES.md` - "running dota headless ~250Mb RAM" (contradicts on-host 5.8 GB);
    `host_timescale` instability; "+clientport 27017 for multiple steam clients."
  - `docker/README.md` - one DotaService per container; `docker run -dp 13337:13337`
    maps the gRPC port only.
- **Valve Developer Wiki - Command Line Options** -
  `https://developer.valvesoftware.com/wiki/Command_Line_Options`
  (`-port`, `-fork <N>`, `-ip`; `-port` is the per-server knob).
- **Source Dedicated Server** -
  `https://developer.valvesoftware.com/wiki/Source_Dedicated_Server`
  (multiple instances via distinct `-port`).
- **bubblewrap** - `https://github.com/containers/bubblewrap` and `man bwrap` (v0.8.0 on
  host): `--ro-bind`/`--bind`/`--tmpfs`/`--unshare-*`/`--unshare-net`/`--die-with-parent`.
- **Ubuntu unprivileged userns restriction / AppArmor** -
  `https://etbe.coker.com.au/2024/04/24/ubuntu-24-04-bubblewrap/` ,
  `https://github.com/containers/bubblewrap/issues/632`.
- **Valve sniper container** (`_v2-entry-point`, `PRESSURE_VESSEL_*`) -
  `https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/main/docs/container-runtime.md`.
- **On-host primary evidence (this doc, Section 1):** `ss -ltn`, `nproc`, `free -g`,
  `bwrap --version`, `readlink`/`ls` on the install - gathered read-only this session.
- **Project memory:** `docs/STEAMLESS_DOTA_RECIPE.md` (Path B, AppArmor step 1,
  open-Q #4/#5), `memory/KNOWN_FAILURES.md` (apparmor userns; 5.8 GB RSS; replay
  truncation; botworldstate 64KB bug; `/tmp` lock), `harness/run_match.sh` (validated
  cvars + Path A), `SESSION_SUMMARY.md` ("bwrap multi-instance ~1-2 days, on one
  account").
