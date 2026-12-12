import json,sys,glob
qs=open(__import__('os').path.join(__import__('os').path.dirname(__file__),'questions.txt')).read().splitlines()
tot=0
for f in sorted(glob.glob(__import__('os').path.join(__import__('os').path.dirname(__file__),'out','*.jsonl'))):
    i=int(__import__('os').path.basename(f)[:2]); calls=[]; errs=0; res=None; tres={}
    for line in open(f):
        try: e=json.loads(line)
        except: continue
        if e.get('type')=='assistant':
            for c in e['message'].get('content',[]):
                if c.get('type')=='tool_use': calls.append((c['id'],c['name'].replace('mcp__gencat__',''),json.dumps(c['input'],ensure_ascii=False)[:110]))
        if e.get('type')=='user':
            for c in e['message'].get('content',[]) if isinstance(e['message'].get('content'),list) else []:
                if c.get('type')=='tool_result':
                    t=c.get('content'); t=json.dumps(t,ensure_ascii=False) if not isinstance(t,str) else t
                    tres[c['tool_use_id']]=('ERR ' if c.get('is_error') else '')+t[:90].replace('\n',' ')
        if e.get('type')=='result': res=e; tot+=e.get('total_cost_usd',0)
    print(f"=== {i:02d} {qs[i]}")
    for id,n,a in calls: print(f"   -> {n} {a}\n      <- {tres.get(id,'?')}")
    if res: print(f"   [{res.get('num_turns')} turns, {res.get('duration_ms',0)//1000}s, ${res.get('total_cost_usd',0):.2f}, {res.get('subtype')}]\n   ANSWER: {(res.get('result') or '')[:900]}")
    else: print("   NO RESULT")
print("TOTAL $",round(tot,2))
