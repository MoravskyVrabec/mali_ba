"""Replays a training log's desktop games and records how the rules play out.

Per game: meeples and empty hexes by round, what removed the meeples, meeple
shortfalls and the goods paid for them, turn mix, routes, goods and score sources.
Compare the runs afterwards with rules_impact_report.py.

The ini must hold the rules the run used, or games won't reproduce (they are dropped
and counted in the last line). Take it from git, e.g.
    git show 3f668fc:open_spiel/python/games/mali_ba/mali_ba.ini > d42.ini   # D042
    git show 40d1916:open_spiel/python/games/mali_ba/mali_ba.ini > e9.ini    # E001-009
The last N complete games are replayed. For a big log, cut a slice first (tail -c).
Laptop games log no moves, so they can't be replayed.

Usage (from open_spiel, PYTHONPATH=build/python:.:open_spiel/python/games):
    nice -n 19 python -m mali_ba.tools.rules_impact LOG INI OUT.json N
"""
import sys,json,re,time
from collections import defaultdict,Counter
import pyspiel
from mali_ba.replay_games import RE_KEY,RE_PLAY,RE_SETUP,RE_FINISHED,apply_string,is_play_line,ReplayMismatch
M=pyspiel.mali_ba
M.set_log_level(M.LogLevel.WARN)
log,ini,out,N=sys.argv[1],sys.argv[2],sys.argv[3],int(sys.argv[4])
game=pyspiel.load_game("mali_ba",{"config_file":ini})
mg=M.downcast_game(game)
nhex=len(mg.get_valid_hexes())
K=lambda k:tuple(int(v) for v in k.strip("()").split(","))
DIRS=[(0,0,0),(1,-1,0),(1,0,-1),(0,1,-1),(-1,1,0),(-1,0,1),(0,-1,1)]
def snap(s): return json.loads(M.downcast_state(s).serialize())
def info(j):
    hm={K(k):len(v) for k,v in j["hexMeeples"].items() if v}
    return hm,sum(hm.values())+len(j.get("midTurnState",{}).get("meeplesInHand",[]))
def cnt(g): return sum(g.values()) if isinstance(g,dict) else sum(g)
def goods(j,p):
    return cnt(j["commonGoods"][p]),cnt(j["rareGoods"][p])
def act(j,p): return [frozenset(K(h) for h in r["hexes"]) for r in j["tradeRoutes"] if r.get("active",True) and r["owner"]==p]
def score(text):
    ps=[];c=None
    for l in text.splitlines():
        m=re.match(r"Player (\d+) \((\w+)\)\s+TOTAL:\s+(-?\d+)",l)
        if m: c={"total":int(m[3])};ps.append(c);continue
        if c is None: continue
        m=re.match(r"\s+Posts \((\d+)x\d+\) \+ Centers \((\d+)x\d+\):\s+(\d+) pts",l)
        if m:c.update(posts=int(m[1]),centers=int(m[2]),build=int(m[3]));continue
        for k,b in (("sets","Unique goods sets"),("lr","Longest route ranking"),("crossed","Regions crossed"),("control","Region control")):
            m=re.match(rf"\s+{b}[^:]*:\s+(-?\d+) pts",l)
            if m:c[k]=int(m[1])
    return ps
def replay(setup,tokens,moves):
    s=game.new_initial_state(); apply_string(s,setup,"setup")
    q={p:list(t) for p,t in tokens.items()}
    while M.downcast_state(s).current_phase()==M.Phase.PLACE_TOKEN:
        apply_string(s,"PlaceToken_"+q[s.current_player()].pop(0),"token")
    j=snap(s);hm,tot=info(j)
    r=dict(start=tot,rounds=[],acts=[Counter() for _ in range(3)],rem=Counter(),steps=[],upg=[],route=[],first={},stuck=[],opts=[])
    turn=0;curp=None
    for i,(p,mv) in enumerate(moves):
        if s.current_player()!=p: raise ReplayMismatch("wrong player","")
        ph=M.downcast_state(s).current_phase()
        kind=mv.split("_")[0]
        if ph==M.Phase.PLAY:
            if turn%3==0: r["rounds"].append((tot,nhex-len(hm)))
            turn+=1
            toks=[K(h) for h,v in j["playerTokens"].items() if p in (v if isinstance(v,list) else [v])] if isinstance(j["playerTokens"],dict) else []
            r["stuck"].append(sum(1 for t in toks if not hm.get(t)))
            r["opts"].append(len(s.legal_actions()))
            r["acts"][p]["T_"+kind]+=1; cs=None
            if kind=="StartMancala":
                h=K(mv.split("_")[1]); r["steps"].append(((turn-1)//3,hm.get(h,0)))
        r["acts"][p][kind]+=1
        r["first"].setdefault(f"{p}{kind}",(turn-1)//3)
        gb=goods(j,p) if kind in("UpgradePost","DeclareRoute") else None
        rb=act(j,p) if kind=="DeclareRoute" else None
        apply_string(s,mv,"move")
        j=snap(s);hm2,t2=info(j)
        if t2!=tot: r["rem"]["mancala" if kind in("StartMancala","MancalaDir","Pass") else kind]+=tot-t2
        if gb:
            ga=goods(j,p)
            rec=dict(p=p,rd=(turn-1)//3,rem=tot-t2,dc=gb[0]-ga[0],dr=gb[1]-ga[1],left=sum(ga))
            if rb is not None:
                ra=act(j,p);new=[x for x in ra if x not in rb];gone=[x for x in rb if x not in ra]
                rec["len"]=len(new[0]) if new else 0
                rec["kind"]="new" if not gone else ("extend" if new and gone[0]<new[0] else "replace")
                r["route"].append(rec)
            else: r["upg"].append(rec)
        hm,tot=hm2,t2
    ds=M.downcast_state(s)
    r["terminal"]=s.is_terminal()
    r["end"]=tot;r["empty"]=nhex-len(hm);r["turns"]=turn;r["moves"]=len(moves)
    r["sc"]=score(ds.get_score_breakdown_string());r["trig"]=int(ds.get_game_end_triggering_player())
    r["goods"]=[goods(j,p) for p in range(3)]
    r["routes"]=[[len(x) for x in act(j,p)] for p in range(3)]
    return r
setups,moves={},defaultdict(list);recs=[];fail=Counter();t0=time.time();dbg=None
games=[]
for line in open(log,errors="replace"):
    if is_play_line(line):
        m=RE_PLAY.search(line)
        if m: moves[(m[1],m[2])].append((int(m[4]),m[5]))
    elif "Starting token placement" in line:
        m=RE_KEY.search(line)
        if m: moves.pop((m[1],m[2]),None);setups.pop((m[1],m[2]),None)
    elif "SETUP layout=" in line:
        m=RE_SETUP.search(line)
        if m:
            try: setups[(m[1],m[2])]=(m[3],{int(x.partition("=")[0][1:]):[c for c in x.partition("=")[2].split(";") if c] for x in m[4].split()})
            except ValueError: pass
    elif "FINISHED in" in line:
        m=RE_FINISHED.search(line)
        if not m: continue
        k=(m[1],m[2]);mv=moves.pop(k,[]);su=setups.pop(k,None)
        if mv and su: games.append((su,mv,m[4],int(m[3])))
print("complete desktop games in slice",len(games))
for su,mv,reason,n in games[-N:]:
    try: r=replay(su[0],su[1],mv)
    except (ReplayMismatch,pyspiel.SpielError) as e:
        fail[getattr(e,"kind","err")]+=1
        if not dbg: dbg=str(e)[:300]
        continue
    r["reason"]=reason;r["n"]=n;recs.append(r)
json.dump(recs,open(out,"w"))
print(out,len(recs),"ok",dict(fail),dbg,f"{time.time()-t0:.0f}s")
