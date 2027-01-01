#!/usr/bin/env python3
import os, sys, json, time
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
from futures_bot.portfolio_sim import Variant, simulate_portfolio
from tools.portfolio_walkforward import GRID_START_MS, PERIODS, prepare_timeframe, fetch_all
from tools.fee_fill_lift import metrics_with_fees, oos_from_runs
TF_MS={"3h":10800000,"4h":14400000,"6h":21600000}
R4_BASE=dict(take_mult=0.5,entry_mode="limit",maker_fees=True,limit_level="ema20",
             fill_pad_atr=0.0,limit_offset_atr=0.5,min_stop_pct=7.0,block_entry_hours=(0,20))
def mk(tf,sig,risk_cap=0.0):
    kw=dict(R4_BASE)
    return Variant(f"c_{tf}_{sig}",f"c_{tf}_{sig}",tf,sig,2.0,**kw)
def run(tf,pairs,v,max_pos,risk_cap=0.0):
    tf_ms=TF_MS[tf]; runs={}
    for pname,ps,pe in PERIODS:
        run=simulate_portfolio(pairs,v,tf_ms,GRID_START_MS,ps,pe,period=pname,max_positions=max_pos,max_open_risk_pct=risk_cap)
        runs[pname]=run
        m=metrics_with_fees(run,v)
        print(f"{v.vid} mp={max_pos} rc={risk_cap} {pname}: trades={m['trades']} win={m['months_summary']['win_rate_pooled_pct']:.2f}% monthly={m['monthly_pct']:+.3f}% dd={m['max_drawdown_pct']:.1f}% peakpos={run.peak_open_positions} peakrisk={run.peak_open_risk_pct:.1f}",flush=True)
    oos=[runs[p[0]] for p in PERIODS[1:]]
    oc=oos_from_runs(oos,v); tr=oc.pop("trades_list")
    oc["peak_open_positions"]=max(r.peak_open_positions for r in oos)
    oc["peak_open_risk_pct"]=max(r.peak_open_risk_pct for r in oos)
    return oc
def main():
    fetch_all()
    out={}
    for tf in ["3h","4h","6h"]:
        sigs=["combo_20_50_ib"]
        ks=sigs+["pa20_daily200_slope"]
        pairs,_,_,_=prepare_timeframe(tf,ks)
        for sig in sigs:
            for mp in [5]:
                v=mk(tf,sig)
                oc=run(tf,pairs,v,mp,0.0)
                out[f"{tf}_{sig}_mp{mp}_uncapped"]=oc
    # capped on 4h
    pairs,_,_,_=prepare_timeframe("4h",["combo_20_50_ib","pa20_daily200_slope"])
    v=mk("4h","combo_20_50_ib")
    oc=run("4h",pairs,v,5,10.0)
    out["4h_combo_20_50_ib_mp5_capped10"]=oc
    # capped on 4h with mp10
    v=mk("4h","combo_20_50_ib")
    oc=run("4h",pairs,v,10,10.0)
    out["4h_combo_20_50_ib_mp10_capped10"]=oc
    json.dump(out, open(os.path.join(ROOT,"logs/study/raise_return","combo2.json"),"w"), indent=2, default=str)
    for k,v in out.items():
        print(k,"monthly=",v["monthly_pct"],"wr=",v["win_rate_pct"],"trades=",v["trades"],"tpm=",v["trades_per_month"],"dd=",v["max_drawdown_pct"],"years=",v["years_positive"],"worstmo=",v["worst_month_pct"],"peakpos=",v["peak_open_positions"],"peakrisk=",v["peak_open_risk_pct"])
if __name__=="__main__":
    main()