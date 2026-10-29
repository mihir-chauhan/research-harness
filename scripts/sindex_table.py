"""Prints the evidence table of docs/S-INDEX.md: the S-index on synthetic libraries (run from the repository root)."""
from rhweb import sindex
def lib(spec): return [{"id": f"{o}-{i}", "owner": o, "q": q} for o, qs in spec.items() for i, q in enumerate(qs)]
S=lambda p,e,w: sindex.compute(p,e)["authors"][w]["S"]
rows=[]
p=lib({"ann":[1.0]*16}); rows.append(("16 verified, accepted papers that nobody has built on yet", S(p,[],"ann")))
for n in (2,4,6,10):
    papers=lib({"star":[1.0]*n}); edges=[]
    for i in range(n):
        for j in range(n):
            c=f"c{i}_{j}"; papers.append({"id":c,"owner":c,"q":1.0}); edges.append({"src":c,"dst":f"star-{i}","kind":"cites"})
    rows.append((f"{n} papers, each cited by {n} independent verified papers (h-index {n})", S(papers,edges,"star")))
p=lib({"ann":[1.0]*5,"bob":[1.0]}); selfish=[{"src":f"ann-{i}","dst":f"ann-{j}","kind":"cites"} for i in range(5) for j in range(5) if i!=j]
rows.append(("5 papers, without / with 20 self-citations", f"{S(p,[],'ann')} / {S(p,selfish,'ann')}"))
p=lib({"ann":[1.0,1.0]}); e=[]
for k in range(50):
    p.append({"id":f"x{k}","owner":f"x{k}","q":0.0}); e+=[{"src":f"x{k}","dst":"ann-0","kind":"cites"},{"src":f"x{k}","dst":"ann-1","kind":"fork"}]
rows.append(("2 papers, without / with 50 sock-puppet accounts whose junk papers cite and fork them", f"{S(lib({'ann':[1.0,1.0]}),[],'ann')} / {S(p,e,'ann')}"))
h=lib({"ann":[1.0]*3}); sp=h+[{"id":f"ann-x{i}","owner":"ann","q":0.0} for i in range(300)]
rows.append(("3 good papers, without / with 300 spam papers", f"{S(h,[],'ann')} / {S(sp,[],'ann')}"))
p=lib({"ann":[1.0],"fan":[1.0]*40,"x1":[1.0],"x2":[1.0],"x3":[1.0],"x4":[1.0]})
fan=[{"src":f"fan-{i}","dst":"ann-0","kind":"cites"} for i in range(40)]; four=[{"src":f"x{k}-0","dst":"ann-0","kind":"cites"} for k in (1,2,3,4)]
rows.append(("1 paper cited 40 times by one admirer / 4 times by 4 independent authors", f"{S(p,fan,'ann')} / {S(p,four,'ann')}"))
cartel=lib({"a":[1.0]*5,"b":[1.0]*5,"c":[1.0]*5}); ce=[]
for x,y in (("a","b"),("b","a"),("a","c"),("c","a"),("b","c"),("c","b")):
    ce+=[{"src":f"{x}-{i}","dst":f"{y}-{j}","kind":"cites"} for i in range(5) for j in range(2)]
fair=lib({"a":[1.0]*5})+[{"id":f"s{k}","owner":f"s{k}","q":1.0} for k in range(20)]; fe=[{"src":f"s{k}","dst":f"a-{k%2}","kind":"cites"} for k in range(20)]
rows.append(("5 papers: gain from a 3-author reciprocal citation cartel (20 citations in) / from 20 independent citations",
  f"+{S(cartel,ce,'a')-S(cartel,[],'a'):.2f} / +{S(fair,fe,'a')-S(fair,[],'a'):.2f}"))
p=lib({"lm":[1.0],"many":[1.0]*30})+[{"id":f"c{k}","owner":f"c{k}","q":1.0} for k in range(30)]
e=[{"src":f"c{k}","dst":"lm-0","kind":"cites"} for k in range(30)]
rows.append(("1 landmark paper cited by 30 independent papers / 30 papers nobody cited", f"{S(p,e,'lm')} / {S(p,e,'many')}"))
for r in rows: print(f"| {r[0]} | {r[1]} |")
base=lib({"t":[1.0]})
p=base+[{"id":f"s{i}","owner":f"s{i}","q":0.3,"g":0.0} for i in range(200)]; e=[{"src":f"s{i}","dst":"t-0","kind":"cites"} for i in range(200)]
print(f"| 1 accepted paper, without / with 200 sybil accounts whose unreviewed papers cite it | {S(base,[],'t')} / {S(p,e,'t')} |")
h=lib({"a":[1.0,1.0],"b":[1.0]}); he=[{"src":"b-0","dst":"a-0","kind":"cites"}]
sp=h+[{"id":f"x{i}","owner":f"x{i}","q":0.2,"g":0.0} for i in range(100)]
print(f"| An honest author, without / with 100 unrelated spam papers elsewhere in the library | {S(h,he,'a')} / {S(sp,he,'a')} |")
ring=lib({"a":[1.0]*5,"b":[1.0]*5,"c":[1.0]*5}); re_=[]
for x,y in (("a","b"),("b","c"),("c","a")): re_+=[{"src":f"{x}-{i}","dst":f"{y}-{j}","kind":"cites"} for i in range(5) for j in range(4)]
print(f"| 5 papers: gain from a one-way ring a->b->c->a (20 citations in) | +{S(ring,re_,'a')-S(ring,[],'a'):.2f} |")
print(f"| 400 accepted papers nobody cited / 10 | {S(lib({'ann':[1.0]*400}),[],'ann')} / {S(lib({'ann':[1.0]*10}),[],'ann')} |")
