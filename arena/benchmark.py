#!/usr/bin/env python3
"""Replay Analyzer & Fast Headless Benchmark for Street Fighter Battle Agents.

Modes:
  1. Replay analysis (default):
     python3 arena/benchmark.py --replay [arena/matches/*.jsonl]
     Breaks down real Codex vs Gemini match logs by range, anti-air damage taken,
     Super meter usage, and simulates how the current gemini-ken/pro_agent.py
     would react to the exact same frames.

  2. Fast headless MAME benchmark (~1600% speed, no video/sound):
     python3 arena/benchmark.py --headless --rompath "$HOME/Downloads;arena/roms"
     Runs headless ssf2t sparring rounds and prints Win %, Net HP, and per-tactic stats.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MATCHES_DIR = ROOT / "arena" / "matches"
KEN_DIR = ROOT / "gemini-ken"


def range_bucket(dx):
    if dx < 65:
        return "close"
    if dx <= 155:
        return "mid"
    return "far"


def analyze_match(path, simulate_ken=True):
    """Parse a match .jsonl log and return structured P1/P2 combat telemetry."""
    if simulate_ken and str(KEN_DIR) not in sys.path:
        sys.path.insert(0, str(KEN_DIR))
    pa = __import__("pro_agent") if simulate_ken else None

    p1_dmg_taken = Counter()
    p2_dmg_taken = Counter()
    p1_air_taken = 0
    p2_air_taken = 0
    p1_max_sup = 0
    p2_max_sup = 0
    p1_super_spends = 0
    p2_super_spends = 0
    projs_seen = 0
    rounds_seen = set()
    final_wins = None
    winner = None

    prev = None
    prev_sup = [0, 0]
    sim_selector = pa.AdaptiveSelector() if pa else None
    sim_actions = Counter()
    sim_supers = 0
    sim_busy_until = 0
    sim_prev_me_mode = 0
    sim_prev_opp_y = 40
    sim_move_count = 0

    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.get("event")
            if kind == "match_result":
                final_wins = ev.get("wins")
                winner = ev.get("winner")
                continue
            if kind != "observation" or ev.get("phase") != "fighting":
                prev = None
                continue
            players = ev.get("players")
            if not players or len(players) < 2:
                continue

            p1, p2 = players[0], players[1]
            rnd = ev.get("round", 0)
            rounds_seen.add(rnd)
            dx = abs(p1["x"] - p2["x"])
            bkt = range_bucket(dx)
            if ev.get("projectiles"):
                projs_seen += 1

            s1 = p1.get("super_meter", 0) or 0
            s2 = p2.get("super_meter", 0) or 0
            p1_max_sup = max(p1_max_sup, s1)
            p2_max_sup = max(p2_max_sup, s2)
            if prev_sup[0] >= 48 and s1 <= 4:
                p1_super_spends += 1
            if prev_sup[1] >= 48 and s2 <= 4:
                p2_super_spends += 1
            prev_sup = [s1, s2]

            if prev is not None and prev.get("round") == rnd:
                op1, op2 = prev["players"][0], prev["players"][1]
                d1 = max(0, op1["health"] - p1["health"])
                d2 = max(0, op2["health"] - p2["health"])
                if d1 > 0:
                    p1_dmg_taken[bkt] += d1
                    if p1["y"] > 50:
                        p1_air_taken += d1
                if d2 > 0:
                    p2_dmg_taken[bkt] += d2
                    if p2["y"] > 50:
                        p2_air_taken += d2
            prev = ev

            # Counterfactual simulation: what would CURRENT pro_agent.py choose on these frames?
            if pa:
                frame = ev.get("frame", 0)
                me_mode = p2.get("action_state", [0, 0])[0]
                opp_mode = p1.get("action_state", [0, 0])[0]
                just_exited = (sim_prev_me_mode == 14 and me_mode in (0, 2))
                sim_prev_me_mode = me_mode
                opp_y = p1["y"]
                opp_falling = opp_y < sim_prev_opp_y
                opp_rising = opp_y > sim_prev_opp_y
                sim_prev_opp_y = opp_y
                if frame >= sim_busy_until:
                    sim_move_count += 1
                    fb_dist = pa.incoming_projectile_dist(ev, p2)
                    opp_dp_rising = (opp_mode in (10, 12) and opp_y > 60 and opp_rising)
                    opp_dp_falling = (opp_mode in (10, 12) and 42 <= opp_y <= 90 and opp_falling)
                    opp_dizzy = bool(p1.get("dizzy", False))
                    lbl, _, commit = pa.decide_ken(
                        ev, sim_move_count, fb_dist, sim_selector, just_exited, opp_dp_falling, opp_dp_rising, opp_dizzy
                    )
                    sim_busy_until = frame + max(1, commit)
                    sim_actions[lbl] += 1
                    if "SUPER!" in lbl:
                        sim_supers += 1

    return {
        "file": path.name,
        "wins": final_wins,
        "winner": winner,
        "rounds": len(rounds_seen),
        "p1_taken": dict(p1_dmg_taken),
        "p2_taken": dict(p2_dmg_taken),
        "p1_air_taken": p1_air_taken,
        "p2_air_taken": p2_air_taken,
        "p1_super": (p1_max_sup, p1_super_spends),
        "p2_super": (p2_max_sup, p2_super_spends),
        "proj_frames": projs_seen,
        "sim_supers": sim_supers,
        "sim_top_actions": sim_actions.most_common(6),
    }


def run_replay(files, limit=5, simulate_ken=True):
    if not files:
        all_logs = sorted(MATCHES_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        files = list(reversed(all_logs[:limit]))
    if not files:
        print(f"No .jsonl match logs found in {MATCHES_DIR}")
        return 1

    p1_matches = p2_matches = 0
    print(f"=== REPLAY ANALYSIS ({len(files)} match{'es' if len(files) != 1 else ''}) ===\n")
    for p in files:
        res = analyze_match(Path(p), simulate_ken=simulate_ken)
        w = res["winner"]
        if w == 1:
            p1_matches += 1
        elif w == 2:
            p2_matches += 1
        tag = "CODEX (P1)" if w == 1 else "GEMINI (P2)" if w == 2 else "INCOMPLETE"
        print(f"[{res['file']}] Winner: {tag} | Score: {res['wins']} ({res['rounds']} rounds)")
        print(
            f"  Codex P1 dmg taken: close={res['p1_taken'].get('close',0)} "
            f"mid={res['p1_taken'].get('mid',0)} far={res['p1_taken'].get('far',0)} "
            f"| anti-air={res['p1_air_taken']} HP | Super peak={res['p1_super'][0]}/48 spends={res['p1_super'][1]}"
        )
        print(
            f"  Gemini P2 dmg taken: close={res['p2_taken'].get('close',0)} "
            f"mid={res['p2_taken'].get('mid',0)} far={res['p2_taken'].get('far',0)} "
            f"| anti-air={res['p2_air_taken']} HP | Super peak={res['p2_super'][0]}/48 spends={res['p2_super'][1]}"
        )
        if simulate_ken:
            top_str = ", ".join(f"{lbl} ({cnt}x)" for lbl, cnt in res["sim_top_actions"][:4])
            print(f"  Current Ken sim: {res['sim_supers']} Super cash-outs | top: {top_str}")
        print()

    if p1_matches + p2_matches:
        print(f"Series Totals (analyzed): Codex {p1_matches} – {p2_matches} Gemini")
    return 0


def run_headless(rompath, script, timeout_sec):
    cfg_dir = "/tmp/mame-bench-cfg"
    nvram_dir = "/tmp/mame-bench-nvram"
    os.makedirs(cfg_dir, exist_ok=True)
    os.makedirs(nvram_dir, exist_ok=True)
    cmd = [
        "mame", "ssf2t",
        "-rompath", rompath,
        "-video", "none",
        "-sound", "none",
        "-nothrottle",
        "-cfg_directory", cfg_dir,
        "-nvram_directory", nvram_dir,
        "-autoboot_script", str(script),
    ]
    print(f"Running headless benchmark ({timeout_sec}s cap): {' '.join(cmd)}", flush=True)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        out = proc.stdout + "\n" + proc.stderr
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") + "\n" + (exc.stderr or "")
    elapsed = time.monotonic() - t0

    wins = len(re.findall(r"ROUND \d+ .*WON", out))
    losses = len(re.findall(r"ROUND \d+ .*LOST", out))
    total = wins + losses
    pct = (100.0 * wins / total) if total else 0.0
    print(f"\n=== HEADLESS BENCHMARK ({elapsed:.1f}s) ===")
    print(f"Rounds: {total} | Wins: {wins} | Losses: {losses} | Win Rate: {pct:.1f}%")
    for line in out.splitlines():
        if any(tok in line for tok in ("SUMMARY", "STAGES", "ROUND ", "NET=")):
            print(" ", line)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", nargs="*", help="Analyze match .jsonl files (omit paths for 5 most recent)")
    parser.add_argument("--limit", type=int, default=3, help="Number of recent matches when --replay has no paths")
    parser.add_argument("--no-sim", action="store_true", help="Skip simulating current pro_agent.py on replay frames")
    parser.add_argument("--headless", action="store_true", help="Run fast headless MAME sparring benchmark")
    parser.add_argument(
        "--rompath",
        default=f"{Path.home() / 'Downloads'};{ROOT / 'arena' / 'roms'}",
        help="MAME -rompath for --headless",
    )
    parser.add_argument("--script", type=Path, default=KEN_DIR / "train_ken.lua", help="Lua harness for --headless")
    parser.add_argument("--timeout", type=int, default=45, help="Max wall-clock seconds for --headless")
    args = parser.parse_args()

    if args.headless:
        return run_headless(args.rompath, args.script, args.timeout)
    return run_replay(args.replay or [], limit=args.limit, simulate_ken=not args.no_sim)


if __name__ == "__main__":
    raise SystemExit(main())
