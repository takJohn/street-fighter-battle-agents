"""One independent scripted HTTP client. P1 pressures, P2 alternates guard and counters."""
import json
import os
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def step(frames, *keys):
    return {"frames": frames, "keys": list(keys)}


def decide(s, player):
    p, opp = s["players"][player-1], s["players"][2-player]
    width = s["horizon"]
    distance = abs(p["x"]-opp["x"])
    if s["phase"] != "fighting":
        return []
    if distance > 108 and s["epoch"] % 3 == 0:
        # Quarter-circle forward + strong punch, for Ryu/Ken.
        return [step(2,"down"),step(2,"down","forward"),step(2,"forward","hp")]
    if distance > 64:
        if player == 2 and s["epoch"] % 4 == 0:
            return [step(3,"jump","forward"),step(min(5,width-3),"hk")]
        return [step(width,"forward")]
    if player == 2 and s["epoch"] % 3 == 0:
        return [step(width,"down","block")]
    attack = "mp" if player == 1 else "hk"
    burst = [step(2,attack),step(2)]
    return burst * (width//4)


def run(player,url,token):
    epoch = 0
    headers = {"Authorization":"Bearer "+token,"Content-Type":"application/json"}
    def request(path, data=None):
        payload = None if data is None else json.dumps(data).encode()
        with urlopen(Request(url+path,data=payload,headers=headers),timeout=3) as r:
            return json.load(r)
    while True:
        state = request("/state")
        if state["phase"]=="complete":
            time.sleep(0.2)
            continue
        if state["epoch"]>epoch:
            epoch=state["epoch"]
            try:
                request("/action", {"epoch":epoch,"steps":decide(state,player)})
            except HTTPError as err:
                if err.code!=409:
                    raise
        time.sleep(0.012)

if __name__=="__main__":
    run(int(sys.argv[1]),sys.argv[2],os.environ["SF2_TOKEN"])
