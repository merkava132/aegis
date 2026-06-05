--[[
  telemetry_spec.lua — offline tests for repo/bots/aegis/telemetry.lua.

  These are NOT a replacement for a real bot-vs-bot match (see
  CLAUDE.md). They're the cheap pre-flight gate the loop driver runs
  to catch syntax errors and obvious bugs before burning 30 minutes
  on a real match.

  What we cover:
    * Telemetry.emit({kind='heartbeat'}) produces a POST with the
      expected JSON shape (kind, match_id, game_time present).
    * Telemetry.emit doesn't crash when CreateHTTPRequest returns nil
      (Dota refuses HTTP in some sandbox modes).
    * Telemetry.match_id() is stable within a process (memoized).
]]

local env = require("stubs.dota_env")

-- Load dkjson once for shape assertions. Same module the bot loads.
local function load_json()
  return require(env.BOTS_DIR .. "/ts_libs/utils/json")
end

describe("Telemetry", function()
  local Telemetry
  local json

  before_each(function()
    env.reset()
    json = load_json()
    Telemetry = require(env.BOTS_DIR .. "/aegis/telemetry")
  end)

  it("emits a POST with the expected JSON shape", function()
    env.set_dota_time(12.5)
    Telemetry.emit({ kind = "heartbeat" })

    assert.are.equal(1, env.request_count())
    local req = env.last_request()

    assert.are.equal("POST", req.method)
    assert.are.equal("http://127.0.0.1:8765/event", req.url)
    assert.are.equal("application/json", req.headers["Content-Type"])
    assert.is_true(req.sent)

    local decoded = json.decode(req.body)
    assert.are.equal("heartbeat", decoded.kind)
    assert.are.equal(12.5, decoded.game_time)
    assert.is_string(decoded.match_id)
    assert.is_truthy(decoded.match_id:match("^aegis%-"))
  end)

  it("does not crash if CreateHTTPRequest returns nil", function()
    env.break_http()
    -- If this raises, busted will fail the test. pcall is defensive
    -- belt-and-suspenders so we can also assert no request was sent.
    local ok, err = pcall(function() Telemetry.emit({ kind = "heartbeat" }) end)
    assert.is_true(ok, "Telemetry.emit raised: " .. tostring(err))
    assert.are.equal(0, env.request_count())
  end)

  it("does not crash if CreateHTTPRequest itself is absent", function()
    -- Earliest sandbox: the global doesn't even exist. telemetry.lua
    -- guards on `CreateHTTPRequest == nil` for exactly this.
    env.remove_http()
    local ok = pcall(function() Telemetry.emit({ kind = "heartbeat" }) end)
    assert.is_true(ok)
    assert.are.equal(0, env.request_count())
  end)

  it("returns a stable match_id within a process", function()
    local a = Telemetry.match_id()
    local b = Telemetry.match_id()
    assert.are.equal(a, b)

    -- And events tag the same id even when emit() generates it.
    Telemetry.emit({ kind = "heartbeat" })
    local sent = json.decode(env.last_request().body)
    assert.are.equal(a, sent.match_id)
  end)
end)

describe("aegis/init", function()
  local json

  before_each(function()
    env.reset()
    json = load_json()
  end)

  it("emits a bot_init event when GetBot is valid", function()
    env.set_bot({ name = "npc_dota_hero_lina", team = 2 })
    require(env.BOTS_DIR .. "/aegis/init")

    assert.are.equal(1, env.request_count())
    local sent = json.decode(env.last_request().body)
    assert.are.equal("bot_init", sent.kind)
    assert.are.equal("npc_dota_hero_lina", sent.bot)
    assert.are.equal("radiant", sent.team)
  end)

  it("is no-op safe when GetBot returns nil", function()
    -- Sandbox edge case: GetBot exists but returns nothing. init.lua
    -- must still load (so subsequent requires don't break) and must
    -- still emit *something* — we report unknown identity rather than
    -- crashing.
    env.no_getbot()
    local ok, err = pcall(function() require(env.BOTS_DIR .. "/aegis/init") end)
    assert.is_true(ok, "init.lua raised when GetBot returned nil: " .. tostring(err))

    local sent = json.decode(env.last_request().body)
    assert.are.equal("bot_init", sent.kind)
    assert.are.equal("unknown", sent.bot)
    assert.are.equal("unknown", sent.team)
  end)

  it("is no-op safe when GetBot raises an error", function()
    -- Defends the pcall in init.lua. Earlier OHA forks have been seen
    -- to make GetBot throw during the brief window before bot
    -- assignment lands.
    env.break_getbot()
    local ok = pcall(function() require(env.BOTS_DIR .. "/aegis/init") end)
    assert.is_true(ok)
    -- Still emits with unknowns so the sidecar records "a bot tried
    -- to load."
    assert.are.equal(1, env.request_count())
    local sent = require(env.BOTS_DIR .. "/ts_libs/utils/json").decode(env.last_request().body)
    assert.are.equal("bot_init", sent.kind)
    assert.are.equal("unknown", sent.bot)
  end)
end)
