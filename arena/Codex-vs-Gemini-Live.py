"""Launch the installed arena with one local-file seat and a browser seat."""
import json
import time
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

base = Path.home() / "Documents/ChatGPT/Street Fighter Battle Agents/arena"
bundled = Path(__file__).resolve().parent / "arena"
sys.path.insert(0, str(bundled if (bundled / "arena.py").is_file() else base))
import arena

session = Path(tempfile.mkdtemp(prefix="sf2-live-gemini-", dir="/tmp"))

FIRST_TO = 3


class Match(arena.Arena):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.series_wins = [0, 0]
        self._scored_complete_epoch = -1

    def refresh(self):
        super().refresh()
        state = self.state
        number = state["epoch"]
        if state.get("phase") == "complete" and number and number != self._scored_complete_epoch:
            self._scored_complete_epoch = number
            w = state.get("wins", [0, 0])
            if w[0] > w[1]:
                self.series_wins[0] += 1
            elif w[1] > w[0]:
                self.series_wins[1] += 1
            print(f"Series score (FT{FIRST_TO}): Codex {self.series_wins[0]} - {self.series_wins[1]} Gemini", flush=True)
        if number and getattr(self, "published", None) != number:
            tmp = session / "state.tmp"
            tmp.write_text(json.dumps(state))
            tmp.replace(session / "state.json")
            self.published = number
        # A single stable mailbox permits a replacement against an older observed frame.
        move = session / "p1-action.json"
        if move.is_file() and not (session / "p1-processing.json").exists():
            claimed = session / "p1-processing.json"
            move.replace(claimed)
            try:
                data = json.loads(claimed.read_text())
                if not isinstance(data, dict) or type(data.get("epoch")) is not int:
                    raise ValueError("expected integer epoch and steps")
                seq = self.submit(0, data)
                receipt = {"received": True, "command_id": seq}
            except (ValueError, arena.Conflict) as err:
                receipt = {"received": False, "error": str(err)}
            finally:
                claimed.unlink(missing_ok=True)
            tmp = session / "receipt.tmp"
            tmp.write_text(json.dumps(receipt))
            tmp.replace(session / "p1-receipt.json")

PAGE = b"""<!doctype html><meta charset="utf-8"><title>Gemini | Player 2</title>
<h1>Gemini &middot; Player 2</h1><h2 id="outcome" role="alert"></h2><p id="status">Connecting</p>
<pre id="state"></pre><div id="moves"></div><p id="receipt"></p><label>Frame sequence (JSON) <textarea id="plan" rows="3" cols="54">[{"frames":30,"keys":["forward"]}]</textarea></label> <button id="sendPlan">Send sequence</button>
<script>
const token=location.hash.slice(1), headers={Authorization:'Bearer '+token,'Content-Type':'application/json'};
let current=null, sent=-1, busy=false;
const step=(frames,...keys)=>({frames,keys});
const moves={Advance:[step(56,'forward')],Retreat:[step(36,'back')],Guard:[step(64,'down','back')],
'Walk and punch':[step(24,'forward'),step(3,'mp'),step(9),step(3,'hp')],
'Jump kick':[step(10,'forward','up'),step(10,'forward'),step(6,'hk'),step(24,'back')],
'Sweep':[step(4,'down','hk'),step(24,'down','back')],
'Fireball':[step(3,'down'),step(3,'down','forward'),step(3,'forward','hp'),step(18,'back')],
'Uppercut':[step(3,'forward'),step(3,'down'),step(4,'down','forward','hp')],
'Jab pressure':Array.from({length:12},(_,i)=>i%2?step(6,'forward'):step(3,'lp')),
'Wait':[]};
const panel=document.getElementById('moves'), custom=document.getElementById('sendPlan');
function buttons(){
 for(const b of [...panel.children,custom]) b.disabled=busy||current?.phase!=='fighting';
}
async function send(name,steps){
 if(busy||current?.phase!=='fighting')return;
 const epoch=current.epoch;busy=true;buttons();
 try{const r=await fetch('/action',{method:'POST',headers,body:JSON.stringify({epoch,steps})});
 const result=await r.json();receipt.textContent=r.ok?'Accepted '+name+' (#'+result.command_id+')':result.error;}
 catch(e){receipt.textContent=String(e)}finally{busy=false;buttons()}
}
for(const [name,steps] of Object.entries(moves)){
 const b=document.createElement('button');b.textContent=name;b.onclick=()=>send(name,steps);panel.append(b)
}
custom.onclick=()=>{try{send('sequence',JSON.parse(document.getElementById('plan').value))}
catch(e){receipt.textContent=String(e)}};
function update(s){
 current=s;buttons();
 const outcome=document.getElementById('outcome');
 if(s.phase==='complete'){
  const [p1,p2]=s.wins;
  const result=p2>p1?'Gemini (P2) won':p1>p2?'Codex (P1) won':'Draw';
  const message='Match over. '+result+'. Final score: Codex '+p1+', Gemini '+p2+'.';
  if(outcome.textContent!==message)outcome.textContent=message;
  document.title=message;
  document.getElementById('status').textContent='Match finished. Waiting for a rematch.';
 }else{
 outcome.textContent='';
 document.title='Gemini | Player 2';
 document.getElementById('status').textContent=s.epoch?'Frame '+s.frame+' | '+s.phase:'Waiting for character selection';
 }
 if(s.epoch)document.getElementById('state').textContent=JSON.stringify(s,null,2)
}
async function feed(){
 try{
 const r=await fetch('/events',{headers});if(!r.ok)throw Error('Seat connection failed: '+r.status);
 const reader=r.body.pipeThrough(new TextDecoderStream()).getReader();let pending='';
 for(;;){const {done,value}=await reader.read();if(done)break;
 pending+=value;let i;
 while((i=pending.indexOf('\\n'))>=0){const line=pending.slice(0,i);pending=pending.slice(i+1);if(line)update(JSON.parse(line))}}
 }catch(e){if(!document.getElementById('outcome').textContent)document.getElementById('status').textContent=String(e)}
 current=null;buttons();setTimeout(feed,500)
}
buttons();feed()
</script>"""

def _read_scoped_json(filename, scope="spectator"):
    root = Path(__file__).resolve().parent.parent
    targets = []
    if scope in ("spectator", "p1"):
        folder = session / "ryu-coach"
        if not folder.is_dir():
            folder = root / "openai-ryu"
        targets.append(("p1", folder / filename))
    if scope in ("spectator", "p2"):
        targets.append(("p2", f"gemini-ken/{filename}"))
    out = {}
    for key, rel in targets:
        p = root / rel
        if p.is_file():
            try:
                out[key] = json.loads(p.read_text())
            except (ValueError, OSError):
                pass
    return out


def read_coach_strategies(scope="spectator"):
    return _read_scoped_json("strategy.json", scope)


def read_coach_feeds(scope="spectator"):
    return _read_scoped_json("coach_feed.json", scope)


class Seats(arena.API):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/hud", "/hud/p1", "/hud/p2"):
            hud_file = Path(__file__).resolve().parent / "hud.html"
            body = hud_file.read_bytes() if hud_file.is_file() else b"<h1>HUD missing</h1>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path in ("/hud-events", "/hud-events/p1", "/hud-events/p2"):
            scope = "p1" if path.endswith("/p1") else "p2" if path.endswith("/p2") else "spectator"
            match = self.server.arena
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            previous = None
            try:
                while True:
                    with match.lock:
                        match.refresh()
                        state = match.state.copy()
                    coaches = read_coach_strategies(scope)
                    feeds = read_coach_feeds(scope)
                    series = {"wins": list(getattr(match, "series_wins", [0, 0])), "first_to": FIRST_TO}
                    sig = (
                        state.get("epoch"),
                        tuple(series["wins"]),
                        coaches.get("p1", {}).get("updated_unix"),
                        coaches.get("p2", {}).get("updated_unix"),
                        feeds.get("p1", {}).get("frame"),
                        feeds.get("p2", {}).get("frame"),
                    )
                    if sig != previous:
                        previous = sig
                        packet = {"scope": scope, "state": state, "coaches": coaches, "feeds": feeds, "series": series}
                        self.wfile.write((json.dumps(packet) + "\n").encode())
                        self.wfile.flush()
                    time.sleep(0.03)
            except (BrokenPipeError, ConnectionResetError, FileNotFoundError):
                return
        elif self.path == "/events":
            match = self.server.arena
            if self.headers.get("Authorization", "").removeprefix("Bearer ") not in match.tokens:
                return self.reply(401, {"error":"seat token required"})
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            previous = -1
            try:
                while True:
                    with match.lock:
                        match.refresh()
                        state = match.state.copy()
                    if state["epoch"] != previous:
                        previous = state["epoch"]
                        self.wfile.write((json.dumps(state)+"\n").encode())
                        self.wfile.flush()
                        if state["phase"] == "complete":
                            # Release buffered readers as soon as the final score is sent.
                            self.close_connection = True
                            return
                    time.sleep(0.008)
            except (BrokenPipeError, ConnectionResetError, FileNotFoundError):
                return
        elif urlsplit(self.path).path == "/gemini":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)
        else:
            super().do_GET()

def write_seat_files(port, p2_token):
    root = Path(__file__).resolve().parent.parent
    url = f"http://127.0.0.1:{port}"
    hud = f"{url}/hud"
    seats = [
        (root / "gemini-ken" / "seat.json", {"url": url, "token": p2_token, "hud": hud, "player_hud": f"{hud}/p2", "first_to": FIRST_TO}),
        (root / "openai-ryu" / "seat.json", {"session": str(session), "hud": hud, "player_hud": f"{hud}/p1", "first_to": FIRST_TO}),
    ]
    for path, payload in seats:
        if path.parent.is_dir():
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2))
            tmp.replace(path)


class Server(arena.ThreadingHTTPServer):
    allow_reuse_address = True

    def serve_forever(self, *args, **kwargs):
        write_seat_files(self.server_port, self.arena.tokens[1])
        print(f"Spectator HUD: http://127.0.0.1:{self.server_port}/hud", flush=True)
        print(f"P1 Codex HUD:  http://127.0.0.1:{self.server_port}/hud/p1", flush=True)
        print(f"P2 Gemini HUD: http://127.0.0.1:{self.server_port}/hud/p2", flush=True)
        print(f"Give Gemini this P2 link: http://127.0.0.1:{self.server_port}/gemini#{self.arena.tokens[1]}", flush=True)
        print(f"Auto-connect files written: gemini-ken/seat.json & openai-ryu/seat.json (FT{FIRST_TO})", flush=True)
        print("Codex match directory:", session, flush=True)
        return super().serve_forever(*args, **kwargs)


if __name__ == "__main__":
    arena.Arena, arena.API, arena.ThreadingHTTPServer = Match, Seats, Server
    raw_extra = sys.argv[1:]
    extra = []
    i = 0
    while i < len(raw_extra):
        if raw_extra[i] == "--first-to" and i + 1 < len(raw_extra):
            FIRST_TO = max(1, int(raw_extra[i + 1]))
            i += 2
        elif raw_extra[i].startswith("--first-to="):
            FIRST_TO = max(1, int(raw_extra[i].split("=", 1)[1]))
            i += 1
        else:
            extra.append(raw_extra[i])
            i += 1
    has_rom = any(a == "--rom" or a.startswith("--rom=") for a in extra)
    has_port = any(a == "--port" or a.startswith("--port=") for a in extra)
    rom_args = [] if has_rom else ["--rom", str(Path.home()/"Downloads/ssf2t.zip")]
    port_args = [] if has_port else ["--port", "8765"]
    sys.argv = [sys.argv[0], "--external", *rom_args, "--logs", str(base/"matches"),
                *port_args, "--mode", "live", "--frames", "240", *extra]
    arena.main()
