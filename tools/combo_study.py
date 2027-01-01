#!/usr/bin/env python3
import os, sys, json, time
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
from futures_bot.portfolio_sim import Variant, simulate_portfolio
from tools.portfolio_walkforward import GRID_START_MS, PERIODS, prepare_timeframe, fetch_all
from tools.fee_fill_lift import metrics_with_fees, oos_from_runs
TF_MS={"4h":14400000}
R4_BASE=dict(take_mult=0.5,entry_mode="limit",maker_fees=True,limit_level="ema20",
             fill_pad_atr=0.0,limit_offset_atr=0.5,min_stop_pct=7.0,block_entry_hours=(0,20))
def mk(vid,sig,mp_extra=None):
    kw=dict(R4_BASE); 
    return Variant(vid,vid,"4h",sig,2.0,**kw)
def run(tf,pairs,v,max_pos):
    tf_ms=TF_MS[tf]; runs={}
    for pname,ps,pe in PERIODS:
        run=simulate_portfolio(pairs,v,tf_ms,GRID_START_MS,ps,pe,period=pname,max_positions=max_pos)
        runs[pname]=run
        m=metrics_with_fees(run,v)
        print(f"{v.vid} mp={max_pos} {pname}: trades={m['trades']} win={m['months_summary']['win_rate_pooled_pct']:.2f}% monthly={m['monthly_pct']:+.3f}% dd={m['max_drawdown_pct']:.1f}% peakpos={run.peak_open_positions} peakrisk={run.peak_open_risk_pct:.1f}",flush=True)
    oos=[runs[p[0]] for p in PERIODS[1:]]
    oc=oos_from_runs(oos,v); tr=oc.pop("trades_list")
    oc["peak_open_positions"]=max(r.peak_open_positions for r in oos)
    oc["peak_open_risk_pct"]=max(r.peak_open_risk_pct for r in oos)
    return oc
def main():
    fetch_all()
    pairs,_,_,_=prepare_timeframe("4h",["combo_20_50","combo_20_50_don","combo_20_50_ib","pa20_daily200_slope"])
    out={}
    for sig in ["combo_20_50","combo_20_50_don","combo_20_50_ib"]:
        for mp in [5,10,20]:
            v=mk(f"combo_{sig}_{mp}",sig)
            oc=run("4h",pairs,v,mp)
            out[f"{sig}_mp{mp}"]=oc
    # pa20 base for reference
    v=mk("pa20_ref", "pa20_daily200_slope")
    for mp in [5,10,20]:
        oc=run("4h",pairs,v,mp)
        out[f"pa20_mp{mp}"]=oc
    json.dump(out, open(os.path.join(ROOT,"logs/study/raise_return","combo.json"),"w"), indent=2, default=str)
    for k,v in out.items():
        print(k, "monthly=",v["monthly_pct"],"wr=",v["win_rate_pct"],"trades=",v["trades"],"tpm=",v["trades_per_month"],"dd=",v["max_drawdown_pct"],"years=",v["years_positive"],"worstmo=",v["worst_month_pct"],"peakpos=",v["peak_open_positions"],"peakrisk=",v["peak_open_risk_pct"])
if __name__=="__main__":
    main()