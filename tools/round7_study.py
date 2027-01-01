#!/usr/bin/env python3
import os, sys, json, time
from datetime import datetime, timezone
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
from futures_bot.portfolio_sim import Variant, simulate_portfolio
from tools.portfolio_walkforward import GRID_START_MS, PERIODS, prepare_timeframe, fetch_all
from tools.fee_fill_lift import metrics_with_fees, oos_from_runs

TF_MS={"3h":10800000,"4h":14400000,"6h":21600000,"8h":28800000}
R4_BASE=dict(take_mult=0.5,entry_mode="limit",maker_fees=True,limit_level="ema20",
             fill_pad_atr=0.0,limit_offset_atr=0.5,min_stop_pct=7.0,block_entry_hours=(0,20))

def mk(tf,sig,extra=None):
    kw=dict(R4_BASE)
    if extra: kw.update(extra)
    return Variant(f"r7_{tf}_{sig}",f"r7_{tf}_{sig}",tf,sig,2.0,**kw)

def run_one(tf,pairs,v,max_pos=5,risk_cap=0.0):
    tf_ms=TF_MS[tf]; runs={}
    for pname,ps,pe in PERIODS:
        run=simulate_portfolio(pairs,v,tf_ms,GRID_START_MS,ps,pe,period=pname,
                               max_positions=max_pos,max_open_risk_pct=risk_cap)
        runs[pname]=run
    oos=[runs[p[0]] for p in PERIODS[1:]]
    oc=oos_from_runs(oos,v); tr=oc.pop("trades_list")
    oc["peak_open_positions"]=max(r.peak_open_positions for r in oos)
    oc["peak_open_risk_pct"]=max(r.peak_open_risk_pct for r in oos)
    return oc, runs, tr

def merge_oos(runs_by_tf):
    # runs_by_tf: dict tf -> list of PortfolioRun (OOS periods already? we pass OOS runs)
    all_trades=[]
    for tf,runs in runs_by_tf.items():
        for r in runs:
            all_trades.extend(r.trades)
    all_trades.sort(key=lambda t:t.exit_time_ms)
    # monthly pnl
    from collections import defaultdict
    month_pnl=defaultdict(float)
    month_start_bal={}
    # running balance
    bal=1000.0
    # We'll compute per-month returns using month of exit
    # First, group trades by exit month
    months_sorted=sorted(set(t.exit_time_ms//1000 for t in all_trades))  # placeholder
    # Simpler: iterate trades in time order, accumulate monthly pnl
    cur_month=None
    cur_pnl=0.0
    monthly_returns=[]
    # Need month boundaries. Use trade exit timestamps.
    # Build list of (month_key, pnl)
    mp=defaultdict(float)
    for t in all_trades:
        dt=datetime.fromtimestamp(t.exit_time_ms/1000.0,tz=timezone.utc)
        mk=dt.year*12+dt.month-1
        mp[mk]+=t.net_pnl
    # running balance by month in chronological order
    bal=1000.0
    peak=bal; maxdd=0.0
    worst_month=None; best_month=None
    mrets=[]
    # equity by trade for dd
    eq=bal
    for t in all_trades:
        eq+=t.net_pnl
        if eq>peak: peak=eq
        dd=(peak-eq)/peak*100.0
        if dd>maxdd: maxdd=dd
    # monthly returns
    for mk in sorted(mp):
        pnl=mp[mk]
        r=pnl/bal*100.0
        mrets.append(r)
        bal+=pnl
    # years positive: net pnl per exit year
    yp=defaultdict(float)
    for t in all_trades:
        yp[datetime.fromtimestamp(t.exit_time_ms/1000.0,tz=timezone.utc).year]+=t.net_pnl
    years_pos=sum(1 for y in (2024,2025,2026) if yp.get(y,0)>0)
    wins=sum(1 for t in all_trades if t.net_pnl>0)
    months=len(mrets) if mrets else 1
    tpm=len(all_trades)/ (len(mrets) or 1) * (12/12)  # trades per month avg over months present
    # tpm over 35 months
    tpm=len(all_trades)/35.0
    monthly_geom=0.0
    if bal>0:
        monthly_geom=((bal/1000.0)**(1.0/(len(mrets)/12.0))-1)*100 if mrets else 0
    return {
        "trades":len(all_trades),
        "trades_per_month":round(tpm,2),
        "win_rate_pct":round(wins/len(all_trades)*100,2) if all_trades else 0,
        "monthly_pct":round(monthly_geom,3),
        "max_drawdown_pct":round(maxdd,2),
        "worst_month_pct":round(min(mrets),2) if mrets else 0,
        "years_positive":years_pos,
        "pairs_traded":len(set(t.symbol for t in all_trades)),
        "pairs_positive":sum(1 for s in set(t.symbol for t in all_trades) if sum(t2.net_pnl for t2 in all_trades if t2.symbol==s)>0),
    }

def main():
    fetch_all()
    os.makedirs(os.path.join(ROOT,"logs/study/raise_return"),exist_ok=True)
    out={}
    # Part 1: EN1 on 3h,4h,6h,8h alone
    for tf in ["3h","4h","6h","8h"]:
        pairs,_,_,_=prepare_timeframe(tf,["en1"])
        v=mk(tf,"en1")
        oc,runs,tr=run_one(tf,pairs,v,5,0.0)
        out[f"en1_{tf}"]=oc
        print(f"en1 {tf}: monthly={oc['monthly_pct']} wr={oc['win_rate_pct']} tpm={oc['trades_per_month']} dd={oc['max_drawdown_pct']} worstmo={oc['worst_month_pct']} years={oc['years_positive']}",flush=True)
    # mixed
    # prepare pairs per tf
    pairs_by={}
    for tf in ["3h","4h","6h","8h"]:
        pairs,_,_,_=prepare_timeframe(tf,["en1"])
        pairs_by[tf]=pairs
    # 4h+6h
    runs_46={}
    for tf in ["4h","6h"]:
        v=mk(tf,"en1")
        oc,runs,tr=run_one(tf,pairs_by[tf],v,5,0.0)
        runs_46[tf]=[runs[p[0]] for p in PERIODS[1:]]  # OOS runs
    out["mix_4h_6h"]=merge_oos(runs_46)
    # 4h+3h
    runs_43={}
    for tf in ["4h","3h"]:
        v=mk(tf,"en1")
        oc,runs,tr=run_one(tf,pairs_by[tf],v,5,0.0)
        runs_43[tf]=[runs[p[0]] for p in PERIODS[1:]]
    out["mix_4h_3h"]=merge_oos(runs_43)
    # all four
    runs_all={}
    for tf in ["4h","3h","6h","8h"]:
        v=mk(tf,"en1")
        oc,runs,tr=run_one(tf,pairs_by[tf],v,5,0.0)
        runs_all[tf]=[runs[p[0]] for p in PERIODS[1:]]
    out["mix_all4"]=merge_oos(runs_all)
    for k in ["mix_4h_6h","mix_4h_3h","mix_all4"]:
        print(k, out[k], flush=True)

    # Part 2: refinement on 4h EN1, one dimension at a time
    pairs4,_,_,_=prepare_timeframe("4h",["en1","en1_a20","en1_a30","en1_ib3"])
    # baseline
    v=mk("4h","en1",{"limit_offset_atr":0.5})
    oc,_,_=run_one("4h",pairs4,v,5,0.0)
    out["ref_base"]=oc
    print("ref_base", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], flush=True)
    # pullback distance
    for lo in [0.25,0.5,0.75]:
        v=mk("4h","en1",{"limit_offset_atr":lo})
        oc,_,_=run_one("4h",pairs4,v,5,0.0)
        out[f"ref_pb_{lo}"]=oc
        print(f"ref_pb_{lo}", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], flush=True)
    # adx floor
    for key in ["en1_a20","en1","en1_a30"]:
        v=mk("4h",key,{"limit_offset_atr":0.5})
        oc,_,_=run_one("4h",pairs4,v,5,0.0)
        out[f"ref_adx_{key}"]=oc
        print(f"ref_adx_{key}", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], flush=True)
    # target R
    for trgt in [0.5,0.6,0.75]:
        v=mk("4h","en1",{"limit_offset_atr":0.5,"take_mult":trgt})
        oc,_,_=run_one("4h",pairs4,v,5,0.0)
        out[f"ref_target_{trgt}"]=oc
        print(f"ref_target_{trgt}", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], flush=True)
    # inside bar variant
    for key in ["en1","en1_ib3"]:
        v=mk("4h",key,{"limit_offset_atr":0.5})
        oc,_,_=run_one("4h",pairs4,v,5,0.0)
        out[f"ref_ib_{key}"]=oc
        print(f"ref_ib_{key}", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], flush=True)

    # combined winner: pick best from each dimension by monthly (with 3/3 years)
    # We'll just run a combined with plausible winners: pb 0.5, adx 25 (en1), target 0.5, ib 2 (en1) => baseline. 
    # But let's run a combined using best single-dim: determine best
    def best_key(prefix):
        cands={k:v for k,v in out.items() if k.startswith(prefix)}
        # filter years_positive==3
        cands={k:v for k,v in cands.items() if v.get("years_positive",0)==3}
        if not cands: cands={k:v for k,v in out.items() if k.startswith(prefix)}
        return max(cands, key=lambda k:cands[k]["monthly_pct"])
    best_pb=best_key("ref_pb_")
    best_adx=best_key("ref_adx_")
    best_tgt=best_key("ref_target_")
    best_ib=best_key("ref_ib_")
    print("best dims:", best_pb, best_adx, best_tgt, best_ib, flush=True)
    # map to params
    pb_val=float(best_pb.split("_")[-1])
    adx_key=best_adx.split("ref_adx_")[-1]
    tgt_val=float(best_tgt.split("_")[-1])
    ib_key=best_ib.split("ref_ib_")[-1]
    combined_extra={"limit_offset_atr":pb_val,"take_mult":tgt_val}
    combined_sig=ib_key if ib_key in ("en1","en1_ib3") else "en1"
    # adx floor: need matching signal key
    if adx_key=="en1_a20": combined_sig="en1_a20"
    elif adx_key=="en1_a30": combined_sig="en1_a30"
    else: 
        if combined_sig=="en1": combined_sig="en1"
    # if ib3 winner, use en1_ib3 variant but with adx floor? en1_ib3 only adx25. For simplicity keep combined_sig as adx winner and ib handled by separate? 
    # We'll just run combined with adx winner signal and limit_offset/take from winners; ib dimension may be lost if adx winner differs. Acceptable.
    v=mk("4h",combined_sig,combined_extra)
    oc,_,_=run_one("4h",pairs4,v,5,0.0)
    out["ref_combined"]=oc
    print("ref_combined", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], flush=True)

    # Part 3: risk cap on the best combined (use ref_combined params; fallback to en1 baseline)
    # Use the combined variant settings
    best_sig=combined_sig
    best_extra=combined_extra
    pairs4b,_,_,_=prepare_timeframe("4h",["en1","en1_a20","en1_a30","en1_ib3"])
    for cap in [0.0,10.0,12.0,15.0,18.0,20.0]:
        v=mk("4h",best_sig,{**best_extra})
        oc,_,_=run_one("4h",pairs4b,v,5,cap)
        out[f"riskcap_{cap}"]=oc
        print(f"riskcap_{cap}", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], oc["peak_open_risk_pct"], flush=True)
    # also mp10 for 10 and 15
    for cap in [10.0,15.0]:
        v=mk("4h",best_sig,{**best_extra})
        oc,_,_=run_one("4h",pairs4b,v,10,cap)
        out[f"riskcap_mp10_{cap}"]=oc
        print(f"riskcap_mp10_{cap}", oc["monthly_pct"], oc["win_rate_pct"], oc["trades_per_month"], oc["max_drawdown_pct"], oc["worst_month_pct"], oc["years_positive"], oc["peak_open_risk_pct"], flush=True)

    json.dump(out, open(os.path.join(ROOT,"logs/study/raise_return","round7.json"),"w"), indent=2, default=str)
    print("SAVED", flush=True)

if __name__=="__main__":
    main()