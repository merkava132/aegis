# Steamless Dota 2 via gbe_fork (Path B)

**Status:** research-only draft, 2026-05-30. **No file on this host has been
modified.** Treat every step below as "needs live testing before we trust it
in `run_match.sh`."

**Audience:** future Claude iteration that has outgrown Path A (Steam Offline
Mode) and needs unlimited local parallelism for self-play. Path A is enough
for v1.2; this is the v1.3+ contingency.

---

## TL;DR

Run the `dota2` binary directly under the Steam Linux Runtime sniper container,
with `libsteam_api.so` replaced by [Detanup01/gbe_fork's](https://github.com/Detanup01/gbe_fork)
drop-in shim. Skip the Steam process entirely. Two prerequisites must be true:
the host's AppArmor `userns` restriction must be relaxed for `bwrap`
(currently it isn't), and `gbe_fork`'s `libsteam_api.so` must be staged next
to `dota2` with a `steam_settings/` folder beside it. Everything else
(`-dedicated`, `+sv_lan 1`, our `-botworldstatetosocket_*` flags) is unchanged
from `run_match.sh`.

Expected payoff: no Steam UI, no `/tmp/source_engine_*.lock` workaround, no
single-account session lock, no AppArmor coupling to the snap Steam binary,
and N parallel `dota2` processes capped only by CPU and ~250 MB RAM each.

---

## What this gives us

| Property | Path A (Steam Offline) | Path B (gbe_fork) |
|---|---|---|
| Steam process required | Yes (`pgrep -x steam`) | No |
| AppArmor coupling to Steam snap | Yes (must launch via Steam tree) | No (but still needs userns for bwrap) |
| Max parallel `dota2` instances | ~3 (lockfile dance + clientport sed) | N = `CPU / 1` and `RAM / 250 MB` |
| Per-instance startup | ~12 s (Steam app-launch handshake) | ~3 s estimated (direct exec, no app launch) |
| Steam account session lock | One active session for matchmaking-aware code paths | None — fully detached |
| Cvar / video settings persistence | Yes (saved in `userdata/`) | No (gbe_fork has no `cfg/` writeback). Irrelevant for `-dedicated`. |
| Steam ToS posture | Compliant (offline mode is supported) | **In violation** — gbe_fork is a Steam API emulator |
| Update cadence | Auto via Steam | Manual; must re-stage `libsteam_api.so` when Valve bumps the ABI |
| Workshop content | Auto-synced when online | Broken; only locally-symlinked vscripts survive |
| Replay upload to dotabuff/etc | Possible | Impossible (no GC pipe) |

Parallelism math: dotaservice's NOTES.md confirms a headless `-dedicated`
Dota uses ~250 MB RAM. On a 32 GB box that's an upper bound of ~120 instances
before swap; CPU is the actual limit. With `host_timescale 2` and our 5-frame
botworldstate cadence, ~6-8 simultaneous matches per modern 16-thread CPU is
realistic. Path A's hard cap of 3 (lockfile + clientport collisions) goes
away entirely because each gbe_fork instance is its own self-contained
"Steam universe" — no shared `/tmp/source_engine_*.lock`, no shared
`27015..27018` port range with the rest of Steam.

---

## Risks and mitigations

### R1. Steam Terms of Service violation
gbe_fork emulates Steam APIs. This is technically a ToS violation even though
Dota 2 is free-to-play and no DRM is bypassed. **Mitigation:** never connect a
gbe_fork-launched instance to Valve's matchmaking. We only ever use
`-dedicated +sv_lan 1`. No Valve account ID, IP, or hardware fingerprint is
sent. Document at top of `run_match_steamless.sh` if/when we build it.

### R2. VAC ban risk
Not applicable in `-dedicated +sv_lan 1` mode — VAC only flags official
matchmaking. Dedicated/LAN servers are explicitly out of VAC scope.

### R3. Drift: Valve bumps Steam API ABI
gbe_fork tracks the public Steamworks SDK. When Valve releases a new SDK
version, gbe_fork releases catch up within days — but during the gap,
new Dota builds may call interface methods the shim returns zero/null for.
**Crash mode:** the engine usually swallows `nullptr` returns from optional
Steam interfaces and continues; rarely, a SIGSEGV in `libsteam_api.so` on
startup. **Mitigation:** pin a known-good gbe_fork release tag and
re-validate after each Dota client update via `harness/run_test_match.sh`
before promoting to the loop. Track via a `STEAMLESS_GBEFORK_TAG` env var.

### R4. AppArmor userns restriction (blocks Path B today)
Ubuntu 24.04 sets `kernel.apparmor_restrict_unprivileged_userns=1`. The
`steam` profile at `/etc/apparmor.d/steam` grants `userns` only to
`/usr/lib/steam/bin_steam.sh` and `/usr/games/steam`. Any other process
calling `srt-bwrap` (which `pressure-vessel-wrap` uses to enter the sniper
container) gets `EPERM` on `unshare(CLONE_NEWUSER)`. **This is the actual
blocker today.** Three mitigations exist (see step 3 below); the recommended
one is installing the `bwrap-userns-restrict` AppArmor profile, which is a
~10 line file that grants `bwrap` the `userns` capability under a confined
profile. Sources:
[etbe blog post](https://etbe.coker.com.au/2024/04/24/ubuntu-24-04-bubblewrap/),
[bubblewrap issue 632](https://github.com/containers/bubblewrap/issues/632).

### R5. Source 2 may quietly degrade on `SteamAPI_Init` returning a stub
Empirically (per
[Goldberg issue 262](https://gitlab.com/Mr_Goldberg/goldberg_emulator/-/issues/262),
Windows test) Dota 2 starts and bot matches play. The one observed caveat —
"can't save cvars/in-game video settings" — is irrelevant for our headless
`-dedicated` use. **Needs-live-test:** does the GC connection attempt loop
log-spam or stall? Probable workaround: `-insecure -nowatchdog` (already in
`run_match.sh`) plus `+sv_lan 1` should keep the engine off the GC code
path entirely.

### R6. Pressure-vessel still required
gbe_fork only replaces the userland Steam API shim. It does **not** replace
the sniper runtime, which Dota 2 requires (`dota.sh` hard-checks
`VERSION_CODENAME=sniper` and aborts otherwise). So we still need
`pressure-vessel-wrap` → `bwrap` → sniper chroot. The host kernel still has
to be modern enough for sniper (it is — sniper is Debian 11 userland, runs
fine on 6.17). **Implication:** if Valve ever drops sniper support for
Dota 2 in favour of a stricter container (e.g. one that demands the Steam
client be alive over a D-Bus pipe), this whole path collapses. No evidence
that's planned.

### R7. Telemetry pipe (`-botworldstatetosocket_*`)
This is our load-bearing channel. It is implemented in `libengine2.so`, not
in `libsteam_api.so` — it does **not** route through Steam. Path B preserves
it 1:1. The ingester (`harness/botworldstate_ingester.py`) connects to
`127.0.0.1:12120/12121` regardless of who launched dota.

---

## 10-step setup recipe

> **DO NOT execute on a live `run_match` host.** Stand up a scratch
> directory under `/tmp/aegis-gbefork-probe/` first and run one match end
> to end. Only then update `harness/run_match.sh`.

### Step 1. Relax the AppArmor userns restriction (one-time, host-wide)

```bash
sudo apt update
sudo apt install -y apparmor-profiles apparmor-utils
sudo install -m 0644 \
  /usr/share/apparmor/extra-profiles/bwrap-userns-restrict \
  /etc/apparmor.d/bwrap-userns-restrict
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
# Verify:
aa-status | grep -E 'bwrap'
```

If `apparmor-profiles` doesn't ship the profile on this Ubuntu point release,
fall back to the kernel sysctl (boot-transient):
```bash
echo 0 | sudo tee /proc/sys/kernel/apparmor_restrict_unprivileged_userns
```
or persistently:
```bash
echo 'kernel.apparmor_restrict_unprivileged_userns = 0' | \
  sudo tee /etc/sysctl.d/60-apparmor-namespace.conf
```
The profile approach is preferred (keeps the restriction in place for
everything except confined `bwrap`).

### Step 2. Fetch the gbe_fork Linux release

The actively maintained successor of Mr_Goldberg/goldberg_emulator is
[Detanup01/gbe_fork](https://github.com/Detanup01/gbe_fork). Releases are
tagged `release-YYYY_MM_DD`. As of this writing the head is
`release-2026_05_30` (updated 2026-05-31). Linux release tarball is
`emu-linux-release.tar.bz2` (~57 MB).

```bash
mkdir -p ${AEGIS_ROOT}/tools/gbefork
cd ${AEGIS_ROOT}/tools/gbefork
GBE_TAG=release-2026_05_30   # pin this!
curl -fL -o emu-linux-release.tar.bz2 \
  "https://github.com/Detanup01/gbe_fork/releases/download/${GBE_TAG}/emu-linux-release.tar.bz2"
tar -xjf emu-linux-release.tar.bz2
# Tarball top-level is `release/` per package_linux.sh; contains:
#   release/regular/x64/libsteam_api.so       <-- the shim we want
#   release/regular/x86/libsteam_api.so       (unused for Dota)
#   release/experimental/x64/libsteam_api.so  (with overlay, do not use for headless)
#   release/tools/generate_interfaces/generate_interfaces_x64
#   release/tools/steamclient_loader/...      (Windows-style loader; unused)
#   release/steam_settings.EXAMPLE/           <-- copy-and-strip template
#   release/README.release.md
#   release/CHANGELOG.md / CREDITS.md
```

If you'd rather build from source (smaller trust surface): clone with
`--recurse-submodules`, then `./build_linux_premake.sh --deps` once
(needs `build-essential gcc-multilib g++-multilib libglx-dev libgl-dev
libx11-dev:i386`), then `./build_linux_premake.sh`. Output is at
`build/linux/gmake/release/regular/x64/libsteam_api.so`. The shim links
dynamically against only `libpthread` and `libdl` — everything else
(`mbedtls`, `libssq`, `protobuf`, `curl`, `zlib`) is statically linked,
so it drops cleanly into both the host and the sniper chroot.

### Step 3. Generate `steam_interfaces.txt` from Dota's stock shim

`gbe_fork` needs to know which interface versions the game expects. Run
the helper tool against Dota's **original** `libsteam_api.so`, not the
replacement:

```bash
DOTA_LIB="${HOME}/.local/share/Steam/steamapps/common/dota 2 beta/game/bin/linuxsteamrt64/libsteam_api.so"
cd ${AEGIS_ROOT}/tools/gbefork/release/tools/generate_interfaces
chmod +x generate_interfaces_x64
./generate_interfaces_x64 "$DOTA_LIB"
# Produces steam_interfaces.txt in cwd. Move it into steam_settings/.
```

The original Dota shim sha256 (as of this research, 2026-05-23 install):
`60ce1b9e142fa18d999c025b353c9faabfc45613bf350b03c38755d694649315`. If this
hash changes after a Dota update, regenerate `steam_interfaces.txt`.

### Step 4. Stage the shim and `steam_settings/` next to `dota2`

The Dota install already has `steam_appid.txt` containing `570` next to
`dota2` (verified). gbe_fork's lookup order is:
1. `steam_settings/steam_appid.txt`
2. cwd `steam_appid.txt`
3. beside-the-shim `steam_appid.txt`  ← Dota gives us this for free
4. env `SteamAppId` / `SteamGameId`

Recommended placement: `steam_settings/steam_appid.txt` so config travels
together. **Do not edit the live Dota install** — stage a sibling tree and
either bind-mount or pass `LD_LIBRARY_PATH`. Concretely:

```bash
STAGE=${AEGIS_ROOT}/tools/gbefork/stage
mkdir -p "$STAGE"
cp ${AEGIS_ROOT}/tools/gbefork/release/regular/x64/libsteam_api.so "$STAGE/"
mkdir -p "$STAGE/steam_settings"
echo 570 > "$STAGE/steam_settings/steam_appid.txt"
mv steam_interfaces.txt "$STAGE/steam_settings/"   # from step 3
# Minimal config — copy only what we need from steam_settings.EXAMPLE:
cat > "$STAGE/steam_settings/configs.main.ini" <<'EOF'
[main::connectivity]
disable_networking=1     ; we never need outbound; -dedicated +sv_lan 1
disable_lobby_creation=1
offline=1
[main::general]
block_unknown_clients=0
EOF
cat > "$STAGE/steam_settings/configs.user.ini" <<'EOF'
[user::general]
account_name=aegis
[user::saves]
local_save_path=./gse_saves    ; portable; no $HOME/.local/share/GSE Saves pollution
EOF
```

### Step 5. Pre-flight the sniper container without Steam

Verify the sniper runtime entry point works without `pgrep steam`:
```bash
SLR=${HOME}/.local/share/Steam/steamapps/common/SteamLinuxRuntime_sniper
# Should drop into a confined shell inside the chroot. Exit it.
PRESSURE_VESSEL_SHELL=instead "$SLR/_v2-entry-point" --verb=waitforexitandrun -- /bin/true
```
If this hangs or fails on `bwrap: setting up uid map: Permission denied`,
return to step 1 — userns is still restricted. If it succeeds, the host is
ready for unbroken Path B execution.

### Step 6. Compose the launch command

Two ways to inject the shim — pick one. **Option A (LD_PRELOAD)** is more
surgical, doesn't touch the install tree, and is reversible. **Option B
(bind-mount)** is more faithful (the engine sees `libsteam_api.so` exactly
where it expects). Start with A.

#### Option A — LD_PRELOAD (recommended for v1.3 trial)
```bash
SLR=${HOME}/.local/share/Steam/steamapps/common/SteamLinuxRuntime_sniper
DOTA="${HOME}/.local/share/Steam/steamapps/common/dota 2 beta"
STAGE=${AEGIS_ROOT}/tools/gbefork/stage
RAD_PORT=12120 ; DIRE_PORT=12121

# Construct LD_PRELOAD AND a settings path the shim will pick up:
# gbe_fork looks for steam_settings/ in cwd or beside the .so. We set cwd to STAGE.
cd "$STAGE"   # so steam_settings/ is in cwd
LD_PRELOAD="$STAGE/libsteam_api.so" \
  "$SLR/_v2-entry-point" --verb=waitforexitandrun -- \
  "$DOTA/game/dota.sh" \
  -dedicated -insecure -nowatchdog -console -condebug -dev \
  +sv_lan 1 +sv_cheats 1 +sv_hibernate_when_empty 0 \
  +dota_bot_practice_script bots \
  +dota_bot_practice_difficulty 4 \
  +dota_bot_practice_gamemode 1 \
  +dota_bot_practice_team 0 \
  +dota_bot_practice_start 1 \
  +dota_quit_after_game 0 \
  +dota_surrender_on_disconnect 0 \
  +dota_bot_allow_human_control 0 \
  +dota_wait_for_players_to_load_timeout 30 \
  +host_timescale 2 \
  +tv_enable 1 +tv_autorecord 1 \
  +map start gamemode 1 \
  -fill_with_bots \
  -botworldstatesocket_threaded \
  -botworldstatetosocket_frames 5 \
  -botworldstatetosocket_radiant $RAD_PORT \
  -botworldstatetosocket_dire    $DIRE_PORT \
  2>&1 | tee /tmp/aegis-gbefork-probe.log
```
**Caveat:** `dota.sh` *adds* `LD_LIBRARY_PATH=bin/linuxsteamrt64:...` and then
re-execs `dota2`. The dynamic loader's name lookup for `libsteam_api.so`
would normally find `bin/linuxsteamrt64/libsteam_api.so` (the real one)
before our `LD_PRELOAD` resolves — but `LD_PRELOAD` wins because the loader
processes preload before `LD_LIBRARY_PATH`. **Needs live test** to confirm
the shim symbol exports actually replace Dota's calls (and aren't shadowed
by a `dlopen("./libsteam_api.so")` inside the engine).

#### Option B — drop-in replacement (more invasive, faster to test)
```bash
DOTA_BIN_DIR="${HOME}/.local/share/Steam/steamapps/common/dota 2 beta/game/bin/linuxsteamrt64"
sudo cp "$DOTA_BIN_DIR/libsteam_api.so" "$DOTA_BIN_DIR/libsteam_api.so.orig"
sudo cp "$STAGE/libsteam_api.so" "$DOTA_BIN_DIR/libsteam_api.so"
sudo ln -sf "$STAGE/steam_settings" "$DOTA_BIN_DIR/steam_settings"
# Then launch normally via _v2-entry-point + dota.sh.
# Rollback: cp libsteam_api.so.orig back.
```
**Risk:** Steam will overwrite this file on next Dota client update,
silently restoring the official shim — match runs will then talk to Valve
again. Wrap Option B with a `verify-shim.sh` hash check at the top of
`run_match.sh`.

### Step 7. Verify `botworldstate` pipe still flows

The protobuf channel is implemented in `libengine2.so` and listens on
`tcp/127.0.0.1:12120`-ish regardless of who provides the Steam shim. From
a second shell, while the match is in `GAME_IN_PROGRESS`:
```bash
ss -ltnp | grep -E '12120|12121'   # should show dota2 LISTEN
# Run our ingester in probe mode:
.venv-botstate/bin/python harness/botworldstate_ingester.py \
  --radiant-port 12120 --dire-port 12121 \
  --out /tmp/gbefork-probe-frames.jsonl --max-frames 5
```
If 5 frames land, gbe_fork has not broken our load-bearing channel.

### Step 8. Verify GSI is unaffected

GSI is HTTP-pushed *from* the dota client *to* `127.0.0.1:3000` based on
the `gamestate_integration_*.cfg` file in `game/dota/cfg/`. It uses the
HTTP cvar machinery, **not** the Steam API. Path B leaves GSI intact.
Verify:
```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3000  # while match active
# Or tail the gsi listener log: tail -f harness/gsi/...log
```

### Step 9. Verify clean exit

The match SIGTERM trap in `run_match.sh` already handles `$DOTA_PID`. With
Path B, `DOTA_PID` is now the direct child of `_v2-entry-point`, not a
distant descendant of `steam`, so SIGTERM delivery is more reliable. **No
code change needed** to `cleanup()` — just confirm that exit code 0 and no
orphan `dota2` is left, via `pgrep -x dota2` after exit.

### Step 10. Parallelism stress test (the actual point of Path B)

Launch 4 matches concurrently, each with its own `STAGE_$i` directory
(so `GSE Saves` and `steam_settings` don't collide) and a unique
`RAD_PORT/DIRE_PORT` pair (`12120+10*i`, `12121+10*i`). Each match should
require no Steam process, no `/tmp/source_engine_*.lock` deletion, and no
`+clientport` munging. Watch:
- 4 `dota2` PIDs, distinct PPIDs under separate `_v2-entry-point`s
- `htop`: 4 × ~250 MB RSS
- 4 × 2 ingester sockets bound
- All four `KILL_AT` deadlines fire cleanly

If this works, the v1.3 `run_match_steamless.sh` is essentially `run_match.sh`
with the Steam pgrep guard removed, the `-applaunch` call replaced by the
LD_PRELOAD+`_v2-entry-point` invocation, and `STAGE_DIR` parameterized per
worker slot.

---

## Open questions (need live test, can't answer from research alone)

1. **Does LD_PRELOAD actually win?** `dota.sh` sets `LD_LIBRARY_PATH` after
   we set `LD_PRELOAD`. Theory says preload always wins for symbol
   resolution, but if the engine does `dlopen("libsteam_api.so", RTLD_NOW)`
   with an absolute path computed from `$ORIGIN`, the dlopen'd copy and
   the preloaded copy coexist. Symbol calls in the engine would go to
   whichever was resolved first via the global symbol table — usually the
   preloaded one. **Test by:** `LD_DEBUG=libs,symbols` and grep for
   `SteamAPI_Init` resolution.

2. **Does the engine log-spam when SteamAPI methods return stubs?** The
   shim returns `nullptr` for unknown interfaces. If Dota's startup calls
   30+ Steam interfaces and logs each `nullptr`, our `console.log` becomes
   useless. **Test by:** examining the first 500 lines of `condebug` log
   under Path B for `[S_API FAIL]` or `Steam.*returned null`.

3. **Will Dota's `Steam_User::GetSteamID()` returning the gbe_fork default
   account ID confuse the bot persona / replay metadata?** Replays are
   tagged with the player's SteamID64. Under gbe_fork this is the configured
   `account_steamid` (default `76561197960287930`). We don't care about
   replay attribution — the .dem is what matters — but the parser
   (`harness/replay_parser.py`) may bail on the synthetic ID. **Test by:**
   running an existing .dem from a gbe_fork match through `replay_parser.py`.

4. **Does `dota2` call `SteamAPI_Init()` at all in `-dedicated` mode?** Per
   the dotaservice NOTES.md author, dedicated mode "is fine" without Steam,
   which suggests SteamAPI_Init either isn't called or its failure is
   non-fatal. If it isn't called, **gbe_fork is unnecessary** — we could
   simply not link to libsteam_api.so at all (or symlink it to /dev/null).
   This would be the simplest possible v1.3. **Test by:** Option B with a
   100-byte stub `libsteam_api.so` that has no symbols. If dota2 launches
   and bot match plays, we don't need gbe_fork at all for Path B; we need
   only the apparmor fix and a direct `_v2-entry-point` invocation.

5. **Multi-instance content cache contention.** Sniper's `pressure-vessel`
   has a `--variable-dir` that caches the unpacked chroot per instance. Four
   parallel `_v2-entry-point` invocations may serialize on this cache. The
   fix is `PRESSURE_VESSEL_VARIABLE_DIR=$STAGE_DIR/pv-var` per worker.
   **Test by:** launching 4 instances back-to-back, timing each first frame.

6. **Does Dota 2 still self-update?** Under Path A the Steam client auto-
   updates Dota when it launches. Under Path B nothing pulls updates. We'd
   need a separate `steamcmd +login anonymous +app_update 570 +quit` cron
   (or just run Path A once a week from a separate user to refresh the
   install). Note `app_update 570` may require a real Steam login because
   Dota is not anonymous-downloadable last I checked — **verify with
   `steamcmd +login anonymous +app_info_print 570`**.

7. **`game/bin/linuxsteamrt64/dota2` `$ORIGIN` rpath.** The binary's
   `RUNPATH=$ORIGIN` means it always finds the libsteam_api.so beside it
   first. `LD_PRELOAD` should still win for symbol resolution but the
   dlopen path may matter for some engine code paths. Option B
   (drop-in replacement) sidesteps this entirely.

---

## Decision tree for adoption

```
Are we hitting the parallelism ceiling under Path A (≥3 matches needed)?
├── No  → stay on Path A indefinitely. This document is dormant.
└── Yes → fix AppArmor (step 1, one-time host change, has security review impact)
         ├── Does open question #4 (does -dedicated need SteamAPI_Init?) probe succeed
         │   with an empty stub libsteam_api.so?
         │   ├── Yes → SHIP THE STUB. We don't need gbe_fork. ToS posture is
         │   │         "we didn't emulate anything, we just removed a library
         │   │         dota chose not to call." Much cleaner.
         │   └── No  → proceed with gbe_fork (steps 2-10). Pin the release tag.
         │            Add a verify-shim hash check in run_match.sh.
         └── How do we frame this in the release notes? Path B is a tooling
             change for self-play scale, not a feature for end users. The bot
             code (repo/bots/) is unchanged.
```

---

## References

- [Detanup01/gbe_fork (active maintained fork)](https://github.com/Detanup01/gbe_fork)
- [Mr_Goldberg/goldberg_emulator (original, abandoned)](https://gitlab.com/Mr_Goldberg/goldberg_emulator)
- [Issue 262: "This works for Dota 2?"](https://gitlab.com/Mr_Goldberg/goldberg_emulator/-/issues/262) — primary "does it work" datapoint
- [gbe_fork README.release.md](https://github.com/Detanup01/gbe_fork/blob/dev/post_build/README.release.md) — config layout, env vars, `steam_appid.txt` precedence
- [gbe_fork build_linux_premake.sh](https://github.com/Detanup01/gbe_fork/blob/dev/build_linux_premake.sh) — Linux build recipe
- [gbe_fork release-2026_05_30](https://github.com/Detanup01/gbe_fork/releases/tag/release-2026_05_30) — current prebuilt Linux tarball, 57 MB
- [dotaservice NOTES.md](https://github.com/TimZaman/dotaservice/blob/master/NOTES.md) — "Running dedicated server without steam is fine", 250 MB RAM headless
- [Ubuntu 24.04 bwrap/apparmor fix (etbe)](https://etbe.coker.com.au/2024/04/24/ubuntu-24-04-bubblewrap/) — bwrap-userns-restrict profile
- [bubblewrap/issues/632](https://github.com/containers/bubblewrap/issues/632) — issue tracking the userns regression
- [Valve sniper container docs](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/main/docs/container-runtime.md) — `_v2-entry-point`, `PRESSURE_VESSEL_*` env vars
- Aegis prior research: `${AEGIS_ROOT}/logs/agent-dota-multi.progress.md` (Path A vs Path B verdict, May 2026)
- Aegis substrate: `${AEGIS_ROOT}/harness/run_match.sh` (current Path A launch), `${AEGIS_ROOT}/harness/botworldstate_ingester.py` (load-bearing telemetry consumer)

---

*Research only. Nothing on this host was modified during the writing of this
document. Next reviewer: validate open question #4 first — it could obviate
the rest of the recipe.*
