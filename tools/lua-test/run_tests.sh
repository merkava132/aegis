#!/usr/bin/env bash
# run_tests.sh — offline Lua test gate for Aegis.
#
# Runs the busted spec suite against repo/bots/aegis/* using the
# vendored Lua 5.1 + busted under tools/lua-test/. Exits non-zero on
# any test failure so loop.py can use this as a cheap pre-flight before
# spinning up a real Dota match.
#
# This is the syntax-and-obvious-bugs gate, not a substitute for the
# real bot-vs-bot match test. See CLAUDE.md for the iteration contract.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

LUA_PREFIX="$HERE/build"
ROCKS_TREE="$HERE/lua_modules"

export PATH="$LUA_PREFIX/bin:$ROCKS_TREE/bin:$PATH"

# Point Lua at: (1) our specs dir so `require("stubs.dota_env")` works,
# (2) the vendored rocks tree, (3) the vendored Lua stdlib.
export LUA_PATH="$HERE/?.lua;$HERE/?/init.lua;$ROCKS_TREE/share/lua/5.1/?.lua;$ROCKS_TREE/share/lua/5.1/?/init.lua;$LUA_PREFIX/share/lua/5.1/?.lua;$LUA_PREFIX/share/lua/5.1/?/init.lua;;"
export LUA_CPATH="$ROCKS_TREE/lib/lua/5.1/?.so;$LUA_PREFIX/lib/lua/5.1/?.so;;"

cd "$HERE"

# --pattern=_spec keeps us from picking up the stub file or this script
# if someone drops it under specs/. --verbose makes the per-test status
# legible in CI logs.
exec busted --verbose --pattern=_spec specs/
