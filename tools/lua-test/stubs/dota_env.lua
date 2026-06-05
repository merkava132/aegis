--[[
  dota_env.lua — minimal mock of the Dota 2 bot Lua environment.

  Goal: give the offline test runner just enough of the bot-script globals
  (GetScriptDirectory, GetBot, DotaTime, CreateHTTPRequest, …) so that
  modules under repo/bots/aegis/ load and run without a live match.

  This is NOT a full Panorama/Source2 emulation. We mock only the surface
  area our aegis/* modules touch. Adding a stub is cheap; only add one
  when a real module needs it.

  Usage in a spec:
      local env = require("stubs.dota_env")
      env.reset()                       -- fresh globals + captured-HTTP buffer
      env.set_bot({ name = "npc_dota_hero_lina", team = 2 })
      env.set_dota_time(42.0)
      -- now require("bots.aegis.telemetry") etc.

  After the spec runs, env.last_request() returns whatever
  CreateHTTPRequest was called with (method, url, headers, body, callback),
  so tests can assert on the JSON shape that would have hit the sidecar.
]]

local M = {}

-- Resolve once: the absolute path to <project-root>/repo/bots, which is
-- what the real Dota engine returns from GetScriptDirectory() when bot
-- scripts run. Computed relative to THIS file so the tests are
-- relocatable.
local function script_dir(level)
  local src = debug.getinfo(level or 2, "S").source
  if src:sub(1, 1) == "@" then src = src:sub(2) end
  return src:match("(.*/)") or "./"
end

local STUB_DIR  = script_dir(1)                                    -- .../tools/lua-test/stubs/
local TOOLS_DIR = STUB_DIR:gsub("/stubs/$", "/")                   -- .../tools/lua-test/
local AEGIS_ROOT = TOOLS_DIR:gsub("/tools/lua%-test/$", "/")       -- .../aegis/
local BOTS_DIR  = AEGIS_ROOT .. "repo/bots"                        -- .../repo/bots
M.BOTS_DIR = BOTS_DIR

-- Make `require(GetScriptDirectory()..'/ts_libs/utils/json')` find the
-- real dkjson copy from the bot fork.
--
-- The aegis modules call `require("<absolute-path>/foo")`. Under stock
-- Lua, `require` substitutes `?` in package.path templates with the
-- module name verbatim — so a leading `?.lua;?/init.lua` template
-- treats the absolute path as the filename itself. That's exactly what
-- we want here and it also matches how Dota's modified loader resolves
-- bot-script requires.
package.path = "?.lua;?/init.lua;" .. package.path
-- Also add the bots dir as a root, so plain `require("aegis.telemetry")`
-- works for tests that prefer it.
package.path = BOTS_DIR .. "/?.lua;" .. BOTS_DIR .. "/?/init.lua;" .. package.path

-- Captured request inbox. CreateHTTPRequest pushes here, tests read it.
local sent_requests = {}

-- Fake bot. set_bot() seeds it, GetBot returns it. set_bot(nil) makes
-- GetBot return nil (the sandbox/edge case init.lua must survive).
local current_bot = nil

-- ------------------------------------------------------------------
-- Bot mock
-- ------------------------------------------------------------------
local function make_bot(spec)
  spec = spec or {}
  return {
    _spec = spec,
    GetUnitName    = function(self) return spec.name or "npc_dota_hero_unknown" end,
    GetTeam        = function(self) return spec.team or 2 end,
    IsHero         = function(self) return spec.is_hero ~= false end,
    IsInvulnerable = function(self) return spec.invulnerable == true end,
    IsIllusion     = function(self) return spec.illusion == true end,
  }
end

-- ------------------------------------------------------------------
-- HTTP request mock
-- ------------------------------------------------------------------
-- Mirrors the real Dota CScriptHTTPRequest object surface that
-- telemetry.lua touches: SetHTTPRequestHeaderValue,
-- SetHTTPRequestRawPostBody, Send(callback).
local function make_request(method, url)
  local req = {
    method   = method,
    url      = url,
    headers  = {},
    body     = nil,
    sent     = false,
    callback = nil,
  }
  function req:SetHTTPRequestHeaderValue(k, v) self.headers[k] = v end
  function req:SetHTTPRequestRawPostBody(content_type, body)
    self.body_content_type = content_type
    self.body = body
  end
  function req:Send(cb)
    self.sent = true
    self.callback = cb
    table.insert(sent_requests, self)
    -- Don't invoke cb by default — the real engine fires it async, and
    -- our tests want to inspect the request without race. Tests can call
    -- req.callback({StatusCode=200}) themselves if they want to drive the
    -- success/failure path.
  end
  return req
end

-- ------------------------------------------------------------------
-- Public test API
-- ------------------------------------------------------------------

-- Reset everything: clear captured requests, drop the bot, restore the
-- default CreateHTTPRequest, and wipe package.loaded for our aegis
-- modules so the next require() re-runs their top-level code (which is
-- where init.lua does its work).
function M.reset()
  sent_requests = {}
  current_bot = make_bot({ name = "npc_dota_hero_lina", team = 2 })

  _G.GetScriptDirectory   = function() return BOTS_DIR end
  _G.DotaTime             = function() return 0.0 end
  _G.GameTime             = function() return 0.0 end
  _G.RealTime             = function() return 0.0 end
  _G.GetBot               = function() return current_bot end
  _G.CreateHTTPRequest    = function(method, url) return make_request(method, url) end
  _G.IsValidUnit          = function(u) return u ~= nil end

  -- Force re-execution of our modules under test on next require.
  for k in pairs(package.loaded) do
    if k:match("^bots%.aegis") or k:match("aegis/telemetry") or k:match("aegis/init") then
      package.loaded[k] = nil
    end
  end
  -- The aegis files require dkjson by absolute-ish path
  -- ("<BOTS_DIR>/ts_libs/utils/json"); package.loaded keys it by the
  -- full string, so just clear anything that smells like our paths.
  for k in pairs(package.loaded) do
    if type(k) == "string" and (k:find("aegis", 1, true) or k:find("ts_libs/utils/json", 1, true)) then
      package.loaded[k] = nil
    end
  end
end

function M.set_bot(spec)
  if spec == nil then
    current_bot = nil
  else
    current_bot = make_bot(spec)
  end
end

-- Force GetBot to return nil OR to raise an error. raise_on_getbot
-- exercises the pcall in init.lua.
function M.break_getbot()
  _G.GetBot = function() error("sandbox: GetBot not available") end
end

function M.no_getbot()
  _G.GetBot = function() return nil end
end

function M.set_dota_time(t)
  _G.DotaTime = function() return t end
end

-- Force CreateHTTPRequest to return nil (engine sometimes refuses).
function M.break_http()
  _G.CreateHTTPRequest = function() return nil end
end

-- Force CreateHTTPRequest itself to be absent (early sandbox).
function M.remove_http()
  _G.CreateHTTPRequest = nil
end

function M.requests()         return sent_requests          end
function M.last_request()     return sent_requests[#sent_requests] end
function M.request_count()    return #sent_requests         end

return M
