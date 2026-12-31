"""Side-by-side table of rules_impact.py outputs, one column per run.

Everything above TIMEOUTS covers games that ended naturally. The shortfall rows
assume the 0.9E01 removal costs (upgrade 2; routes 2,3,4,5) and show nan for runs
without the traders rule.

Usage: python rules_impact_report.py d42.json e9.json ...
"""
import json,os,sys,statistics as st
from collections import Counter,defaultdict
med=lambda x:st.median(x) if x else float('nan'); mean=lambda x:st.mean(x) if x else float('nan')
D={os.path.basename(p)[:-5]:json.load(open(p)) for p in sys.argv[1:]}
rows=[]
def add(n,f,fmt="{:.1f}"):
    v=[]
    for k,R in D.items():
        try:v.append(fmt.format(f([r for r in R if 'Max' not in r['reason']],k)))
        except Exception as e:v.append("err "+str(e)[:20])
    print(f"{n:52s}"+"".join(f"{x:>12s}" for x in v))
print(" "*52+"".join(f"{k:>12s}" for k in D))
print("all games",[len(R) for R in D.values()],"non-terminal",[sum(not r['terminal'] for r in R) for R in D.values()])
for k,R in D.items(): print(k,Counter(r['reason'] for r in R).most_common(5))
w=lambda r:max(range(3),key=lambda p:r['sc'][p]['total'])
add("natural games",lambda R,k:len(R),"{:.0f}")
add("natural %",lambda R,k:100*len(R)/len(D[k]))
add("rounds median",lambda R,k:med([r['turns']/3 for r in R]))
add("decisions median",lambda R,k:med([r['moves'] for r in R]))
add("meeples left end median",lambda R,k:med([r['end'] for r in R]))
add("% gone median",lambda R,k:med([100*(1-r['end']/r['start']) for r in R]))
add("empty hexes end /82",lambda R,k:med([r['empty'] for r in R]))
for rd in (5,10,15,20,25,30): add(f"meeples at round {rd} (running)",lambda R,k:med([r['rounds'][rd][0] for r in R if len(r['rounds'])>rd]))
for rd in (10,20,30): add(f"empty hexes round {rd}",lambda R,k:med([r['rounds'][rd][1] for r in R if len(r['rounds'])>rd]))
for c in("mancala","PlacePost","UpgradePost","DeclareRoute"): add("removed/game "+c,lambda R,k:mean([r['rem'].get(c,0) for r in R]))
add("removed/round",lambda R,k:mean([(r['start']-r['end'])/(r['turns']/3) for r in R]),"{:.2f}")
for c in("StartMancala","TakeIncome","UpgradePost","Pass"):
    add("turn share % "+c,lambda R,k:100*sum(a.get("T_"+c,0) for r in R for a in r['acts'])/sum(r['turns'] for r in R))
for c in("PlacePost","UpgradePost","DeclareRoute","TakeIncome"): add("per player/game "+c,lambda R,k:mean([a.get(c,0) for r in R for a in r['acts']]))
add("posts per mancala %",lambda R,k:100*sum(a.get("PlacePost",0) for r in R for a in r['acts'])/sum(a.get("T_StartMancala",0) for r in R for a in r['acts']))
for lo,hi in((0,5),(5,15),(15,25),(25,99)):
    add(f"meeples lifted per mancala, rounds {lo}-{hi}",lambda R,k:mean([n for r in R for d,n in r['steps'] if lo<=d<hi]),"{:.2f}")
    add(f"  % mancala from an empty hex",lambda R,k:100*mean([n==0 for r in R for d,n in r['steps'] if lo<=d<hi]))
for a,b in((0,5),(5,15),(15,25),(25,99)):
    add(f"options at turn start rounds {a}-{b}",lambda R,k:mean([x for r in R for x in r['opts'][3*a:3*b]]))
    add(f"  own tokens on empty hexes",lambda R,k:mean([x for r in R for x in r['stuck'][3*a:3*b]]),"{:.2f}")
add("% turns all 3 tokens on empty",lambda R,k:100*mean([x==3 for r in R for x in r['stuck']]))
for c in("UpgradePost","DeclareRoute"):
    add("first round "+c,lambda R,k:med([r['first'][f"{p}{c}"] for r in R for p in range(3) if f"{p}{c}" in r['first']]))
    add("  never %",lambda R,k:100*mean([f"{p}{c}" not in r['first'] for r in R for p in range(3)]))
# Runs under the traders rule: only there does a post cost 3 meeples (1 + 2).
E=[k for k,R in D.items() if any(r["rem"].get("PlacePost",0)>1.5*sum(a.get("PlacePost",0) for a in r["acts"]) for r in R)]
C={3:2,4:3,5:4,6:5}
def short(R,typ):
    o=[]
    for r in R:
        for x in r[typ]:
            due=2 if typ=="upg" else C.get(x['len'],0)
            paid=(x['dc']+2*x['dr']) if typ=="route" else None
            o.append((due-x['rem'],x,r))
    return o
for t in("upg","route"):
    add(f"{t}: short of meeples %",lambda R,k:100*mean([m>0 for m,_,_ in short(R,t)]) if k in E else float('nan'))
    for a,b in((0,15),(15,25),(25,99)): add(f"   rounds {a}-{b}",lambda R,k:100*mean([m>0 for m,x,_ in short(R,t) if a<=x['rd']<b]) if k in E else float('nan'))
    add("   meeples missing when short",lambda R,k:mean([m for m,_,_ in short(R,t) if m>0]) if k in E else float('nan'),"{:.2f}")
add("route shortfall: common paid",lambda R,k:mean([x['dc'] for m,x,_ in short(R,'route') if m>0]),"{:.2f}")
add("route shortfall: rare paid",lambda R,k:mean([x['dr'] for m,x,_ in short(R,'route') if m>0]),"{:.2f}")
add("route shortfall: couldn't pay in full %",lambda R,k:100*mean([x['dc']+2*x['dr']<2*m for m,x,_ in short(R,'route') if m>0]))
add("games with any shortfall %",lambda R,k:100*mean([any(m>0 for t in("upg","route") for m,_,_ in short([r],t)) for r in R]) if k in E else float('nan'))
def sfwin(R,win): return mean([sum(m for t in("upg","route") for m,x,_ in short([r],t) if m>0 and x['p']==p) for r in R for p in range(3) if (p==w(r))==win])
add("missing meeples paid: winner",lambda R,k:sfwin(R,True) if k in E else float('nan'),"{:.2f}")
add("missing meeples paid: others",lambda R,k:sfwin(R,False) if k in E else float('nan'),"{:.2f}")
for c in("PlacePost","UpgradePost","DeclareRoute","TakeIncome"):
    add(f"winner-minus-others {c}",lambda R,k:mean([r['acts'][w(r)].get(c,0)-mean([r['acts'][p].get(c,0) for p in range(3) if p!=w(r)]) for r in R]),"{:+.2f}")
for L in(3,4,5,6): add(f"routes declared of length {L} %",lambda R,k:100*mean([x['len']==L for r in R for x in r['route']]))
for t in("new","extend","replace"): add(f"declarations {t} %",lambda R,k:100*mean([x['kind']==t for r in R for x in r['route']]))
add("active routes end",lambda R,k:mean([len(q) for r in R for q in r['routes']]))
add("  players at 4 %",lambda R,k:100*mean([len(q)==4 for r in R for q in r['routes']]))
add("  players over 4 %",lambda R,k:100*mean([len(q)>4 for r in R for q in r['routes']]))
add("centers end",lambda R,k:mean([s['centers'] for r in R for s in r['sc']]))
add("common held end",lambda R,k:mean([g[0] for r in R for g in r['goods']])); add("rare held end",lambda R,k:mean([g[1] for r in R for g in r['goods']]))
add("total score mean",lambda R,k:mean([s['total'] for r in R for s in r['sc']]))
add("winning score median",lambda R,k:med([max(s['total'] for s in r['sc']) for r in R]))
cats=("build","sets","lr","crossed","control")
for c in cats: add(f"share % {c}",lambda R,k:100*mean([s.get(c,0) for r in R for s in r['sc']])/mean([s['total'] for r in R for s in r['sc']]))
def lead(r):
    q=w(r);return max(cats,key=lambda c:r['sc'][q].get(c,0)-max(r['sc'][p].get(c,0) for p in range(3) if p!=q))
for c in cats: add(f"biggest lead of winner % {c}",lambda R,k:100*mean([lead(r)==c for r in R]))
mg=lambda r:(lambda t:t[0]-t[1])(sorted((s['total'] for s in r['sc']),reverse=True))
add("margin median",lambda R,k:med([mg(r) for r in R])); add("won by <10 %",lambda R,k:100*mean([mg(r)<10 for r in R]))
add("set points median",lambda R,k:med([s['sets'] for r in R for s in r['sc']])); add("players at 120+ sets %",lambda R,k:100*mean([s['sets']>=120 for r in R for s in r['sc']]))
add("ender won %",lambda R,k:100*mean([r['trig']==w(r) for r in R]))
for p in range(3): add(f"wins seat {p+1} %",lambda R,k:100*mean([w(r)==p for r in R]))
print("\nTIMEOUTS")
for k,R in D.items():
    T=[r for r in R if 'Max' in r['reason']]
    if T: print(k,len(T),"end meeples",med([r['end'] for r in T]),"empty",med([r['empty'] for r in T]),"rounds",med([r['turns']/3 for r in T]))
