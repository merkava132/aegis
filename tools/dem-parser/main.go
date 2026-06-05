// dem-parser: minimal Dota 2 .dem -> summary JSON extractor for Aegis.
//
// Approach: use dotabuff/manta. The "ground truth" for the match summary
// lives in two places of a Source 2 replay:
//
//   1. CDemoFileInfo (a single trailer message): match_id, duration, winner,
//      and per-slot hero+team.
//   2. The CDOTA_PlayerResource entity (K/D/A/level via m_vecPlayerTeamData)
//      plus CDOTA_DataRadiant / CDOTA_DataDire (net worth / last hits / denies /
//      total earned gold & xp via m_vecDataTeam). Slots 0..4 on each side
//      entity correspond to that team's roster. GPM/XPM aren't stored directly;
//      we derive them as totalEarned / (duration/60).
//
// Objectives are pulled from CMsgDOTACombatLogEntry events of type
// DOTA_COMBATLOG_TEAM_BUILDING_KILL. Building names are interned in the
// "CombatLogNames" string table; we resolve them via LookupStringByIndex.
//
// Output: JSON on stdout. Schema matches harness/replay_parser.py.
//
// Tradeoff note: we deliberately do NOT try to be a full match exporter.
// We only surface what the loop needs to learn from games. If a field is
// missing from the replay (e.g. K/D/A on an aborted/short bot match),
// we emit a zero value rather than crashing.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"sort"
	"strings"

	"github.com/dotabuff/manta"
	"github.com/dotabuff/manta/dota"
)

func stringContains(s, sub string) bool { return strings.Contains(s, sub) }

type heroOut struct {
	Slot     int    `json:"slot"`
	Hero     string `json:"hero"`
	Team     string `json:"team"`
	Kills    int32  `json:"kills"`
	Deaths   int32  `json:"deaths"`
	Assists  int32  `json:"assists"`
	GPM      int32  `json:"gpm"`
	XPM      int32  `json:"xpm"`
	NetWorth int32  `json:"net_worth"`
	LastHits int32  `json:"last_hits"`
	Denies   int32  `json:"denies"`
	Level    int32  `json:"level"`
	PlayerID uint64 `json:"steam_id,omitempty"`
	IsBot    bool   `json:"is_bot"`
}

type objectiveOut struct {
	T          float32 `json:"t"`
	Kind       string  `json:"kind"`
	Side       string  `json:"side"`            // team that LOST the building (derived from name)
	Killer     string  `json:"killer,omitempty"` // attacking team per combat log
	Name       string  `json:"name,omitempty"`
}

type summary struct {
	MatchIDDem string         `json:"match_id_dem"`
	Duration   float32        `json:"duration"`
	Winner     string         `json:"winner"`
	Heroes     []heroOut      `json:"heroes"`
	Objectives []objectiveOut `json:"objectives"`
	Warnings   []string       `json:"warnings,omitempty"`
}

// Manta team ids: 2 = radiant, 3 = dire.
func teamName(id int32) string {
	switch id {
	case 2:
		return "radiant"
	case 3:
		return "dire"
	default:
		return fmt.Sprintf("team_%d", id)
	}
}

func teamNameU(id uint32) string {
	return teamName(int32(id))
}

func winnerName(id int32) string {
	switch id {
	case 2:
		return "radiant"
	case 3:
		return "dire"
	case 0:
		return "none"
	default:
		return fmt.Sprintf("team_%d", id)
	}
}

func main() {
	help := flag.Bool("help", false, "print usage and exit")
	out := flag.String("out", "", "write JSON to this path instead of stdout")
	flag.Parse()

	if *help || flag.NArg() != 1 {
		fmt.Fprintln(os.Stderr, "usage: dem-parser [--out file.json] path/to/replay.dem")
		fmt.Fprintln(os.Stderr, "writes a match-summary JSON document (see schema in main.go)")
		if *help {
			os.Exit(0)
		}
		os.Exit(2)
	}

	path := flag.Arg(0)
	f, err := os.Open(path)
	if err != nil {
		die("open %s: %v", path, err)
	}
	defer f.Close()

	p, err := manta.NewStreamParser(f)
	if err != nil {
		die("new parser: %v", err)
	}

	s := &summary{
		Heroes:     []heroOut{},
		Objectives: []objectiveOut{},
		Winner:     "unknown",
	}

	// Per-slot stats accumulated from three entity sources, keyed by slot 0..9.
	latestStats := map[int32]*heroOut{}
	getSlot := func(slot int32) *heroOut {
		if ho, ok := latestStats[slot]; ok {
			return ho
		}
		ho := &heroOut{Slot: int(slot)}
		latestStats[slot] = ho
		return ho
	}

	// Totals for GPM/XPM derivation (gold/xp earned over the match).
	totalGold := map[int32]int32{}
	totalXP := map[int32]int32{}

	p.OnEntity(func(e *manta.Entity, op manta.EntityOp) error {
		switch e.GetClassName() {
		case "CDOTA_PlayerResource":
			// K/D/A and level: indexed 0..9 by full game slot.
			for slot := int32(0); slot < 24; slot++ {
				pre := fmt.Sprintf("m_vecPlayerTeamData.%04d.", slot)
				if !e.Exists(pre + "m_iKills") {
					continue
				}
				kills, _ := e.GetInt32(pre + "m_iKills")
				deaths, _ := e.GetInt32(pre + "m_iDeaths")
				assists, _ := e.GetInt32(pre + "m_iAssists")
				level, _ := e.GetInt32(pre + "m_iLevel")
				ho := getSlot(slot)
				ho.Kills = kills
				ho.Deaths = deaths
				ho.Assists = assists
				ho.Level = level
			}
		case "CDOTA_DataRadiant", "CDOTA_DataDire":
			// Slots 0..4 here map to game-slot 0..4 (Radiant) or 5..9 (Dire).
			base := int32(0)
			if e.GetClassName() == "CDOTA_DataDire" {
				base = 5
			}
			for i := int32(0); i < 5; i++ {
				pre := fmt.Sprintf("m_vecDataTeam.%04d.", i)
				if !e.Exists(pre + "m_iNetWorth") {
					continue
				}
				nw, _ := e.GetInt32(pre + "m_iNetWorth")
				lh, _ := e.GetInt32(pre + "m_iLastHitCount")
				dn, _ := e.GetInt32(pre + "m_iDenyCount")
				tg, _ := e.GetInt32(pre + "m_iTotalEarnedGold")
				tx, _ := e.GetInt32(pre + "m_iTotalEarnedXP")
				slot := base + i
				ho := getSlot(slot)
				ho.NetWorth = nw
				ho.LastHits = lh
				ho.Denies = dn
				totalGold[slot] = tg
				totalXP[slot] = tx
			}
		}
		return nil
	})

	p.Callbacks.OnCMsgDOTACombatLogEntry(func(m *dota.CMsgDOTACombatLogEntry) error {
		if m.GetType() != dota.DOTA_COMBATLOG_TYPES_DOTA_COMBATLOG_TEAM_BUILDING_KILL {
			return nil
		}
		// Target = the building destroyed (e.g. npc_dota_badguys_tower1_top).
		// Derive owning side from the name; the AttackerTeam field's semantics
		// in this event type are inconsistent across patches, so we trust the
		// name as ground truth and surface AttackerTeam separately as "killer".
		nameIdx := int32(m.GetTargetName())
		name, _ := p.LookupStringByIndex("CombatLogNames", nameIdx)
		side := "unknown"
		switch {
		case stringContains(name, "goodguys"):
			side = "radiant"
		case stringContains(name, "badguys"):
			side = "dire"
		}
		s.Objectives = append(s.Objectives, objectiveOut{
			T:      m.GetTimestamp(),
			Kind:   "building",
			Side:   side,
			Killer: teamNameU(m.GetAttackerTeam()),
			Name:   name,
		})
		return nil
	})

	p.Callbacks.OnCDemoFileInfo(func(info *dota.CDemoFileInfo) error {
		s.Duration = info.GetPlaybackTime()
		gi := info.GetGameInfo().GetDota()
		if gi != nil {
			s.MatchIDDem = fmt.Sprintf("%d", gi.GetMatchId())
			s.Winner = winnerName(gi.GetGameWinner())
			for slot, pi := range gi.GetPlayerInfo() {
				ho := latestStats[int32(slot)]
				if ho == nil {
					ho = &heroOut{Slot: slot}
					latestStats[int32(slot)] = ho
				}
				ho.Hero = pi.GetHeroName()
				ho.Team = teamName(pi.GetGameTeam())
				ho.PlayerID = pi.GetSteamid()
				ho.IsBot = pi.GetIsFakeClient()
			}
		}
		return nil
	})

	if err := p.Start(); err != nil {
		s.Warnings = append(s.Warnings, fmt.Sprintf("parse error (partial result): %v", err))
	}

	// Derive GPM/XPM = totalEarned / minutes_played.
	minutes := s.Duration / 60.0
	if minutes > 0 {
		for slot, ho := range latestStats {
			if tg, ok := totalGold[slot]; ok {
				ho.GPM = int32(float32(tg) / minutes)
			}
			if tx, ok := totalXP[slot]; ok {
				ho.XPM = int32(float32(tx) / minutes)
			}
		}
	}

	// Materialize hero list sorted by slot for stable output.
	slots := make([]int32, 0, len(latestStats))
	for k := range latestStats {
		slots = append(slots, k)
	}
	sort.Slice(slots, func(i, j int) bool { return slots[i] < slots[j] })
	for _, k := range slots {
		s.Heroes = append(s.Heroes, *latestStats[k])
	}

	if s.MatchIDDem == "" {
		s.Warnings = append(s.Warnings, "no CDemoFileInfo seen — replay may be truncated or in-progress")
	}

	enc := json.NewEncoder(os.Stdout)
	if *out != "" {
		f, err := os.Create(*out)
		if err != nil {
			die("create %s: %v", *out, err)
		}
		defer f.Close()
		enc = json.NewEncoder(f)
	}
	enc.SetIndent("", "  ")
	if err := enc.Encode(s); err != nil {
		die("encode: %v", err)
	}
}

func die(format string, args ...interface{}) {
	fmt.Fprintf(os.Stderr, "dem-parser: "+format+"\n", args...)
	os.Exit(1)
}
