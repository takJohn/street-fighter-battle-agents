"""Live LLM Coach for Street Fighter II Battle Agents (Coach + Fighter architecture).

Watches a fighter's `coach_feed.json` every few seconds and between rounds, calls an LLM
(Gemini API for Ken, OpenAI API for Ryu, or a built-in rule-based coach if no API key is set),
and atomically writes `strategy.json` so the 60fps fighter adapts its live gameplan mid-match.

Usage:
  python3 arena/coach.py --dir gemini-ken --fighter ken --provider gemini
  python3 arena/coach.py --dir openai-ryu --fighter ryu --provider openai
"""
import argparse
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

VALID_STANCES = ("balanced", "rushdown", "zoning", "anti_fireball", "bait_dp", "turtle")

SYSTEM_PROMPT = """You are a world-class Super Street Fighter II Turbo coach giving live mid-match adjustments.
You receive a compact JSON summary of the current match (round, clock, HP, score, average distance,
opponent projectile count, opponent jump count, and recent tactic net damage).
Respond with ONLY a single JSON object (no markdown fences) matching this schema:
{
  "stance": "balanced" | "rushdown" | "zoning" | "anti_fireball" | "bait_dp" | "turtle",
  "aggression": 0.0 to 1.0,
  "fireball_bias": 0.0 to 1.0,
  "jump_bias": 0.0 to 1.0,
  "callout": "Short 5-12 word coaching callout for the broadcast HUD"
}
Guidelines:
- If opponent spams fireballs and pins us far (and our jumps aren't getting anti-aired): use "anti_fireball".
- If jump_damage_taken >= 24 or jump tactics appear in worst_tactics: drop jump_bias <= 0.15 and tell the fighter to stay grounded, walk & block.
- If super_ready is true: look for anti-air or whiff-punish Super cash-out opportunities.
- If we have a big life lead late in the round: use "turtle" or "zoning" with low jump_bias.
- If opponent is jumping in or mashing DPs up close: use "bait_dp" with low aggression.
- If we are trailing and need to open them up: use "rushdown" with high aggression.
"""


def clamp(val, lo, hi, default):
    try:
        return max(lo, min(hi, float(val)))
    except (TypeError, ValueError):
        return default


def sanitize_strategy(raw):
    if not isinstance(raw, dict):
        return default_strategy("Invalid LLM output; holding balanced")
    stance = raw.get("stance", "balanced")
    if stance not in VALID_STANCES:
        stance = "balanced"
    return {
        "stance": stance,
        "aggression": round(clamp(raw.get("aggression"), 0.0, 1.0, 0.55), 2),
        "fireball_bias": round(clamp(raw.get("fireball_bias"), 0.0, 1.0, 0.5), 2),
        "jump_bias": round(clamp(raw.get("jump_bias"), 0.0, 1.0, 0.4), 2),
        "callout": str(raw.get("callout") or f"Switching to {stance}")[:96],
        "updated_unix": round(time.time(), 2),
    }


def default_strategy(callout="Balanced neutral gameplan"):
    return {
        "stance": "balanced",
        "aggression": 0.55,
        "fireball_bias": 0.50,
        "jump_bias": 0.40,
        "callout": callout,
        "updated_unix": round(time.time(), 2),
    }


def heuristic_coach(feed, fighter):
    """Fallback coach when no API key is configured — still adapts dynamically to live telemetry."""
    my_hp = feed.get("my_hp", 144)
    opp_hp = feed.get("opp_hp", 144)
    lead = my_hp - opp_hp
    clock = feed.get("clock", 99)
    avg_dx = feed.get("avg_dx", 150)
    opp_projs = feed.get("opp_projectiles_seen", 0)
    opp_jumps = feed.get("opp_jumps_seen", 0)
    jump_dmg = float(feed.get("jump_damage_taken", 0) or 0)
    worst = feed.get("worst_tactics") or []
    super_ready = bool(feed.get("super_ready", False) or feed.get("super_meter", 0) >= 48)
    worst_net = min((float(w.get("net", 0)) for w in worst), default=0.0)

    if fighter == "ryu" and feed.get("close_damage_taken", 0) >= 20:
        return sanitize_strategy({
            "stance": "bait_dp",
            "aggression": 0.35,
            "callout": "Taking hits inside. Guard and let Ken commit.",
        })
    if (lead >= 10 and clock <= 25) or (lead >= 24 and clock <= 50):
        return sanitize_strategy({
            "stance": "turtle",
            "aggression": 0.25,
            "fireball_bias": 0.65,
            "jump_bias": 0.10,
            "callout": f"Protect the +{lead} HP lead — guard & anti-air!",
        })
    if (lead < 0 and clock <= 35) or (lead <= -15 and clock <= 65):
        return sanitize_strategy({
            "stance": "rushdown",
            "aggression": 0.90,
            "fireball_bias": 0.25,
            "jump_bias": 0.60,
            "callout": f"Down {lead} HP ({clock}s left) — close in & pressure now!",
        })
    if jump_dmg >= 24:
        return sanitize_strategy({
            "stance": "balanced",
            "aggression": 0.55,
            "fireball_bias": 0.55,
            "jump_bias": 0.10,
            "callout": "Jumps getting anti-aired — stay grounded, walk & block!",
        })
    if super_ready and avg_dx <= 155 and lead <= 15:
        return sanitize_strategy({
            "stance": "bait_dp" if lead >= -10 else "rushdown",
            "aggression": 0.70,
            "fireball_bias": 0.35,
            "jump_bias": 0.20,
            "callout": "Super meter full — bait a whiff or jump for Shoryureppa!",
        })
    if opp_projs >= 4 and avg_dx >= 170:
        return sanitize_strategy({
            "stance": "anti_fireball",
            "aggression": 0.70,
            "fireball_bias": 0.25 if fighter == "ken" else 0.60,
            "jump_bias": 0.25 if jump_dmg >= 15 else 0.55,
            "callout": "Heavy fireball wall — neutral-jump far, walk & punish!",
        })
    if opp_jumps >= 3 or worst_net <= -35:
        return sanitize_strategy({
            "stance": "bait_dp",
            "aggression": 0.40,
            "fireball_bias": 0.55,
            "jump_bias": 0.15,
            "callout": "Getting countered — tighten guard, bait DP & whiff punish!",
        })
    if lead <= -20:
        return sanitize_strategy({
            "stance": "rushdown",
            "aggression": 0.85,
            "fireball_bias": 0.30,
            "jump_bias": 0.65,
            "callout": "Down on health — push in and force mixups!",
        })
    if fighter == "ryu":
        return sanitize_strategy({
            "stance": "zoning",
            "aggression": 0.45,
            "fireball_bias": 0.75,
            "jump_bias": 0.20,
            "callout": "Control mid-screen with Hadouken + anti-air DP.",
        })
    return sanitize_strategy({
        "stance": "balanced",
        "aggression": 0.60,
        "fireball_bias": 0.45,
        "jump_bias": 0.45,
        "callout": "Mix fireballs with cr.MK cancels and throws.",
    })


def parse_json_text(text):
    text = text.strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    return json.loads(text)


def call_gemini(feed, fighter, model):
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": f"Fighter: {fighter.upper()}\nLive telemetry:\n{json.dumps(feed)}"}]}],
        "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
    }
    req = Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=8) as r:
        data = json.load(r)
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return sanitize_strategy(parse_json_text(text))


def call_openai(feed, fighter, model):
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return None
    url = "https://api.openai.com/v1/chat/completions"
    body = {
        "model": model,
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Fighter: {fighter.upper()}\nLive telemetry:\n{json.dumps(feed)}"},
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    req = Request(url, data=json.dumps(body).encode(), headers=headers)
    with urlopen(req, timeout=8) as r:
        data = json.load(r)
    text = data["choices"][0]["message"]["content"]
    return sanitize_strategy(parse_json_text(text))


def write_strategy(path, strat):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(strat, indent=2))
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="Fighter directory (e.g. gemini-ken or openai-ryu)")
    parser.add_argument("--fighter", choices=["ken", "ryu"], required=True)
    parser.add_argument("--provider", choices=["gemini", "openai", "heuristic"], default="heuristic")
    parser.add_argument("--model", default="")
    parser.add_argument("--interval", type=float, default=3.0, help="Seconds between coaching updates")
    parser.add_argument("--rematch", action="store_true", help="Stay running across rematches in a First-to-N set")
    args = parser.parse_args()

    model = args.model or ("gemini-2.5-flash" if args.provider == "gemini" else "gpt-4o-mini")
    feed_path = args.dir / "coach_feed.json"
    strat_path = args.dir / "strategy.json"

    write_strategy(strat_path, default_strategy(f"{args.fighter.upper()} coach connected ({args.provider})"))
    print(f"Coach active for {args.fighter.upper()} in {args.dir} (provider={args.provider}, model={model})", flush=True)

    last_mtime = 0.0
    last_call = 0.0
    while True:
        time.sleep(0.25)
        if not feed_path.is_file():
            continue
        mtime = feed_path.stat().st_mtime
        if mtime <= last_mtime:
            continue
        try:
            feed = json.loads(feed_path.read_text())
        except (ValueError, OSError):
            continue
        if feed.get("phase") == "complete":
            print(f"[{args.fighter.upper()} COACH] Match complete: wins={feed.get('wins')}", flush=True)
            if not args.rematch:
                return
            last_mtime = mtime
            continue
        now = time.monotonic()
        force = feed.get("phase") == "between_rounds"
        if not force and (now - last_call) < args.interval:
            continue

        last_mtime = mtime
        last_call = now
        strat = None
        try:
            if args.provider == "gemini":
                strat = call_gemini(feed, args.fighter, model)
            elif args.provider == "openai":
                strat = call_openai(feed, args.fighter, model)
        except (HTTPError, URLError, TimeoutError, KeyError, ValueError) as err:
            print(f"[{args.fighter.upper()} COACH] LLM call failed ({err}); using heuristic fallback.", flush=True)

        if strat is None:
            strat = heuristic_coach(feed, args.fighter)

        write_strategy(strat_path, strat)
        print(
            f"[{args.fighter.upper()} COACH R{feed.get('round')} t={feed.get('clock')}] "
            f"stance={strat['stance']} agg={strat['aggression']} fb={strat['fireball_bias']} jmp={strat['jump_bias']} "
            f"| {strat['callout']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
