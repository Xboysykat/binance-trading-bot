import json, os, sys, time
ROOT="/workspace/chats/8c597743922be93c118b15e7"
sys.path.insert(0, ROOT)
from tools.portfolio_walkforward import PERIODS, prepare_timeframe, combine_oos, GRID_START_MS, TF_MS
from futures_bot.portfolio_sim import Variant, simulate_portfolio

TF="4h"; tf_ms=TF_MS[TF]
OOS=[p for p in PERIODS if p[0].startswith("OOS_")]
pairs, dropped, med_atr, gaps = prepare_timeframe(TF, ["en1_a30"], limit_pairs=None)
print("pairs", len(pairs), "dropped", dropped)

RUN_PARAMS={}
BASE=dict(take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
          fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
          block_entry_hours=(0,20))

def mk(vid, **kw):
    params=dict(BASE)
    params.update(kw.pop("extra", {}))
    signal_key=kw.pop("signal_key","en1_a30")
    stop_atr=kw.pop("stop_atr",2.0)
    manage=kw.pop("manage","none")
    trail_atr=kw.pop("trail_atr",1.5)
    partial_at=kw.pop("partial_at",0.0)
    v=Variant(vid, vid, TF, signal_key, stop_atr, manage=manage, trail_atr=trail_atr,
              partial_at=partial_at, **params)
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
    combined["worst_month_abs_usdt"]=round(min(r.end_balance for r in runs)*0,2)
    return combined

variants=[]
# current
variants.append(mk("BASE", risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0))
# partial take
variants.append(mk("PARTIAL_0.5", partial_at=0.5, risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0))
# breakeven
variants.append(mk("BE_1R", manage="be", risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0))
# trail
variants.append(mk("TRAIL_1.5", manage="trail", trail_atr=1.5, risk_pct=2.0, max_positions=5, max_open_risk_pct=10.0))
# more slots/cap
for mp,cap in [(8,10),(10,10),(8,15),(10,20),(12,20)]:
    variants.append(mk(f"POS{mp}_CAP{cap}", risk_pct=2.0, max_positions=mp, max_open_risk_pct=float(cap)))

results={}
t0=time.time()
for i,v in enumerate(variants,1):
    print(f"[{i}/{len(variants)}] {v.vid} ...", flush=True)
    t1=time.time()
    try:
        res=run_variant(v)
        results[v.vid]=res
        print(f"  monthly={res['monthly_pct']:+.3f}% dd={res['max_drawdown_pct']:.2f}% worst={res['worst_month_pct']:+.2f}% tpm={res['trades_per_month']:.2f} wr={res['win_rate_pct']:.2f}% years={res['years_positive']}/3 pairs+={res['pairs_positive']}/{res['pairs_traded']} peakpos={res['peak_open_positions']} peakrisk={res['peak_open_risk_pct']:.2f} ({time.time()-t1:.0f}s)", flush=True)
    except Exception as e:
        print("  ERROR", repr(e), flush=True)
        results[v.vid]={"error":str(e)}

out={"variants":results}
path="/workspace/chats/8c597743922be93c118b15e7/logs/study/tradeoff/results.json"
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path,"w") as f: json.dump(out, f, indent=2, default=str)
print("saved", path)
print("total time", round(time.time()-t0,1))
