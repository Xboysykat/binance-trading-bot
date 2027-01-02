import json, os, sys, time
ROOT="/workspace/chats/8c597743922be93c118b15e7"
sys.path.insert(0, ROOT)
from tools.portfolio_walkforward import PERIODS, prepare_timeframe, combine_oos, GRID_START_MS, TF_MS
from futures_bot.portfolio_sim import Variant, simulate_portfolio

TF="4h"; tf_ms=TF_MS[TF]
OOS=[p for p in PERIODS if p[0].startswith("OOS_")]
pairs, dropped, med_atr, gaps = prepare_timeframe(TF, ["en1_a20","en1","en1_a30","en1_a35"], limit_pairs=None)
print("pairs", len(pairs), "dropped", dropped)

RUN_PARAMS={}
BASE=dict(
    take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
    fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
    block_entry_hours=(0,20),
)

def mk(vid, **kw):
    params=dict(BASE)
    params.update(kw.pop("extra", {}))
    signal_key=kw.pop("signal_key","en1_a30")
    stop_atr=kw.pop("stop_atr",2.0)
    v=Variant(vid, vid, TF, signal_key, stop_atr, **params)
    RUN_PARAMS[vid]=kw
    return v

def run_variant(v):
    rp=RUN_PARAMS[v.vid]
    runs=[]
    for name,ps,pe in OOS:
        run=simulate_portfolio(
            pairs, v, tf_ms, GRID_START_MS, ps, pe, period=name,
            risk_pct=rp["risk_pct"],
            max_positions=rp["max_positions"],
            max_open_risk_pct=rp["max_open_risk_pct"],
            equity_stop_pct=rp.get("equity_stop_pct",0.0),
            max_leverage=5, fee_rate=0.0005,
        )
        runs.append(run)
    combined=combine_oos(runs, 1000.0)
    combined.pop("trades_list", None)
    trades=[t for r in runs for t in r.trades]
    combined["wins"]=sum(1 for t in trades if t.net_pnl>0)
    combined["losses"]=sum(1 for t in trades if t.net_pnl<=0)
    combined["years_detail"]=[(r.period, round(r.end_balance,2)) for r in runs]
    combined["peak_open_risk_pct"]=max(r.peak_open_risk_pct for r in runs)
    combined["peak_open_positions"]=max(r.peak_open_positions for r in runs)
    return combined

variants=[]
for r in [1.0,1.25,1.5,2.0]:
    variants.append(mk(f"RISK_{r}", signal_key="en1_a30", stop_atr=2.0,
        extra={"limit_offset_atr":0.5}, risk_pct=r, max_positions=5, max_open_risk_pct=10.0, equity_stop_pct=0.0))
for t in [0.4,0.5,0.75,1.0]:
    variants.append(mk(f"TARGET_{t}", signal_key="en1_a30", stop_atr=2.0,
        extra={"limit_offset_atr":0.5, "take_mult":t}, risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0, equity_stop_pct=0.0))
for a in [20,25,30,35]:
    key={20:"en1_a20",25:"en1",30:"en1_a30",35:"en1_a35"}[a]
    variants.append(mk(f"ADX_{a}", signal_key=key, stop_atr=2.0,
        extra={"limit_offset_atr":0.5}, risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0, equity_stop_pct=0.0))
for p in [0.25,0.5,0.75]:
    variants.append(mk(f"PULLBACK_{p}", signal_key="en1_a30", stop_atr=2.0,
        extra={"limit_offset_atr":p}, risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0, equity_stop_pct=0.0))
for mp in [2,3,4,5]:
    variants.append(mk(f"MAXPOS_{mp}", signal_key="en1_a30", stop_atr=2.0,
        extra={"limit_offset_atr":0.5}, risk_pct=2.0, max_positions=mp, max_open_risk_pct=10.0, equity_stop_pct=0.0))
for cap in [4,6,8,10]:
    variants.append(mk(f"RISKCAP_{cap}", signal_key="en1_a30", stop_atr=2.0,
        extra={"limit_offset_atr":0.5}, risk_pct=2.0, max_positions=5, max_open_risk_pct=float(cap), equity_stop_pct=0.0))
for st in [1.5,2.0,2.5]:
    variants.append(mk(f"STOP_{st}", signal_key="en1_a30", stop_atr=st,
        extra={"limit_offset_atr":0.5}, risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0, equity_stop_pct=0.0))
for es in [6,8,10]:
    variants.append(mk(f"EQUITYSTOP_{es}", signal_key="en1_a30", stop_atr=2.0,
        extra={"limit_offset_atr":0.5}, risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0, equity_stop_pct=float(es)))

results={}
t0=time.time()
for i,v in enumerate(variants,1):
    print(f"[{i}/{len(variants)}] {v.vid} ...", flush=True)
    t1=time.time()
    try:
        res=run_variant(v)
        results[v.vid]=res
        print(f"  monthly={res['monthly_pct']:+.3f}% dd={res['max_drawdown_pct']:.2f}% worst={res['worst_month_pct']:+.2f}% tpm={res['trades_per_month']:.2f} wr={res['win_rate_pct']:.2f}% years={res['years_positive']}/3 pairs+={res['pairs_positive']}/{res['pairs_traded']} wins={res['wins']} ({time.time()-t1:.0f}s)", flush=True)
    except Exception as e:
        print("  ERROR", repr(e), flush=True)
        results[v.vid]={"error":str(e)}

def best_of(prefix):
    cands=[(vid,r) for vid,r in results.items() if vid.startswith(prefix) and "error" not in r]
    if not cands: return None
    return max(cands, key=lambda x: x[1]["monthly_pct"])[0]

winners={
    "risk": best_of("RISK_"),
    "target": best_of("TARGET_"),
    "adx": best_of("ADX_"),
    "pullback": best_of("PULLBACK_"),
    "maxpos": best_of("MAXPOS_"),
    "riskcap": best_of("RISKCAP_"),
    "stop": best_of("STOP_"),
    "equity": best_of("EQUITYSTOP_"),
}
print("dimension winners", winners)

risk_val=float(winners["risk"].split("_")[1])
target_val=float(winners["target"].split("_")[1])
adx_val=int(winners["adx"].split("_")[1])
adx_key={20:"en1_a20",25:"en1",30:"en1_a30",35:"en1_a35"}[adx_val]
pullback_val=float(winners["pullback"].split("_")[1])
maxpos_val=int(winners["maxpos"].split("_")[1])
riskcap_val=float(winners["riskcap"].split("_")[1])
stop_val=float(winners["stop"].split("_")[1])
equity_val=float(winners["equity"].split("_")[1])

combined=mk("COMBINED", signal_key=adx_key, stop_atr=stop_val,
    extra={"limit_offset_atr":pullback_val, "take_mult":target_val},
    risk_pct=risk_val, max_positions=maxpos_val, max_open_risk_pct=riskcap_val, equity_stop_pct=equity_val)
print("COMBINED params", risk_val,target_val,adx_val,pullback_val,maxpos_val,riskcap_val,stop_val,equity_val)
res=run_variant(combined)
results["COMBINED"]=res
print(f"COMBINED monthly={res['monthly_pct']:+.3f}% dd={res['max_drawdown_pct']:.2f}% worst={res['worst_month_pct']:+.2f}% tpm={res['trades_per_month']:.2f} wr={res['win_rate_pct']:.2f}% years={res['years_positive']}/3 pairs+={res['pairs_positive']}/{res['pairs_traded']} wins={res['wins']}", flush=True)

out={"generated_at":time.strftime("%Y-%m-%dT%H:%M:%S"), "variants":results, "dimension_winners":winners, "combined_params":{"risk":risk_val,"target":target_val,"adx":adx_val,"pullback":pullback_val,"maxpos":maxpos_val,"riskcap":riskcap_val,"stop":stop_val,"equity":equity_val}}
path="/workspace/chats/8c597743922be93c118b15e7/logs/study/low_drawdown/results.json"
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path,"w") as f: json.dump(out, f, indent=2, default=str)
print("saved", path)
print("total time", round(time.time()-t0,1))
