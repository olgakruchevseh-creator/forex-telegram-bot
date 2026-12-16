"""Stage105: 4 модели ICT. Свечи повторяют картинки: снятие закрывается ЗА минимумом."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import ict_entry_models as X
from analysis import Candle

U,B,W=.0010,1.1000,.12
def path(a,way):
    out=[]
    for w in way:
        n=max(1,round(abs(w-a))); out+=[a+(w-a)*(i+1)/n for i in range(n)]; a=w
    return out
M={1:[4.0,.9,-.5,7,3.6,11],2:[4.0,.9,-.5,7.2,5.5,7.4,3.6,11],3:[4.0,.9,-.5,9,2.2,12],4:[2.2,0]*4+[2.2,.9,-.8,-1.9,4.8,2.4,9]}
def h1bars(model,sgn=1):
    q=-3 if model==4 else -1
    cl=[c+q for c in [2,1.5,2,1.2,1.8,1]*6+[-.2,.6]]
    cl+=[q-.4]+[2.5,6,9,11]+path(11,[14,12,16,13,15,11,13,9,11])   # импульс H4 -> зона
    cl+=path(11,[8,9.5,5,6.5,0])+path(0,M[model])
    t=datetime(2026,9,7,tzinfo=timezone.utc); out=[]; p=cl[0]
    for c in cl:
        while t.weekday()>4: t+=timedelta(hours=1)
        v=(p,max(p,c)+W,min(p,c)-W,c)
        if sgn<0: v=(-v[0],-v[2],-v[1],-v[3])
        out.append((t,tuple(B+U*z for z in v))); p=c; t+=timedelta(hours=1)
    return out
def split(h,mins=15):
    out=[]; n=60//mins
    for t,(o,hh,l,c) in h:
        pts=[o,(l if c>=o else hh),(hh if c>=o else l),c]
        at=lambda u:(lambda i:pts[i]+(pts[i+1]-pts[i])*(u*3-i))(min(2,int(u*3)))
        for j in range(n):
            xs=[at((j+z/30)/n) for z in range(31)]+[pts[q] for q in range(4) if j/n<=q/3<=(j+1)/n]
            out.append((t+timedelta(minutes=mins*j),(xs[0],max(xs),min(xs),xs[30])))
    return out
def agg(h,hrs):
    g={}
    for t,v in h:
        k=t.replace(hour=t.hour//hrs*hrs) if hrs<24 else t.replace(hour=0)
        a=g.get(k); g[k]=(a[0],max(a[1],v[1]),min(a[2],v[2]),v[3]) if a else v
    return sorted(g.items())
mk=lambda r:[Candle(t.strftime("%Y-%m-%d %H:%M:%S"),*v) for t,v in r]
def market(model,sgn=1):
    h=h1bars(model,sgn); pre=agg(h,4)[0]
    h4=[(pre[0]-timedelta(hours=4*k),(pre[1][0],pre[1][0]+U,pre[1][0]-U,pre[1][0])) for k in range(20,0,-1)]+agg(h,4)
    return {"H1":mk(h),"M15":mk(split(h)),"H4":mk(h4),"D1":mk(agg(h,24))}


PAIR = "EUR/USD"
NAMES = {1: "уровень + слом + FVG", 2: "приманка IDM", 3: "FVG в зоне OTE", 4: "коробка"}


def ev(k):
    return X.evaluate(PAIR, k["M15"], k["H1"], k["H4"], k["D1"])


def entry(model, sgn=1):
    k = market(model, sgn)
    return next(e for e in ev(k) if e["state"] == "ENTRY"), k


def upto(k, moment):
    mins = {"M15": 15, "H1": 60, "H4": 240, "D1": 1440}
    return {tf: [b for b in bars if X._dt(b.dt) + timedelta(minutes=mins[tf]) <= moment] for tf, bars in k.items()}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "ICT4_PAIRS", [PAIR])
    monkeypatch.setattr(cfg, "ICT4_SKIP_HOURS_UTC", ())


@pytest.mark.parametrize("model", [1, 2, 3, 4])
@pytest.mark.parametrize("sgn", [1, -1])
def test_every_picture_is_recognised_both_ways(model, sgn):
    e, _ = entry(model, sgn)
    assert e["model"] == model and e["side"] == ("LONG" if sgn > 0 else "SHORT")
    assert e["return_bars"] >= 1                      # двухсвечное снятие, как на картинках
    assert (e["stop"] - e["entry"]) * sgn < 0 < (e["tp2"] - e["tp1"]) * sgn
    assert e["rr_tp2"] >= 1.5 and NAMES[model] in X.format_entry(e)


@pytest.mark.parametrize("model", [1, 2, 3, 4])
def test_mirror_is_exact(model):
    a, b = entry(model, 1)[0], entry(model, -1)[0]
    for key in ("entry", "stop", "tp1", "tp2", "extreme"):
        assert a[key] - B == pytest.approx(B - b[key], abs=1e-9)


@pytest.mark.parametrize("model", [1, 2, 3, 4])
def test_entry_does_not_need_or_change_with_future_bars(model):
    e, k = entry(model)
    tc = X._dt(e["trigger_close_utc"])
    now = next(x for x in ev(upto(k, tc)) if x["key"] == e["key"])
    assert now == e
    before = [x["state"] for x in ev(upto(k, tc - timedelta(minutes=15))) if x["key"] == e["key"]]
    assert before == ["WAIT"]


def test_no_senior_zone_no_setup():
    k = market(1)
    assert X.evaluate(PAIR, k["M15"], k["H1"], [], []) == []


def test_new_low_after_break_cancels():
    k = market(1)
    e, _ = entry(1)
    cut = upto(k, X._dt(e["break_close_utc"]) + timedelta(hours=1))
    last = cut["M15"][-1]
    cut["M15"].append(Candle((X._dt(last.dt) + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S"),
                             last.close, last.close, e["extreme"] - .001, e["extreme"] - .0005))
    x = next(x for x in ev(cut) if x["key"] == e["key"])
    assert (x["state"], x["reason"]) == ("DEAD", "NEW_EXTREME")


def test_live_cycle_wait_entry_tp(env):
    e, k = entry(1)
    tc = X._dt(e["trigger_close_utc"])
    seen, follow, t = [], [], X._dt(e["break_close_utc"])
    while t <= tc + timedelta(hours=10):
        m = {PAIR: upto(k, t)}
        for text in X.process_market(m, [], t):
            img = X.image_for_alert(text)
            assert img is not None and img.getvalue()[:4] == b"\x89PNG"
            seen.append(text); assert X.mark_delivered(text)
        for fid, text in X.followups(m, t):
            follow.append(fid.rsplit("|", 1)[1]); X.mark_followup_delivered(fid)
        t += timedelta(minutes=15)
    assert len(seen) == 2 and "ЖДЁМ ОТКАТ" in seen[0] and "Вход:" in seen[1]
    assert follow == ["TP1", "TP2"]
    assert "Модель 1" in X.stats_text() and "1 сд." in X.stats_text()


def test_undelivered_entry_is_retried_then_expires(env):
    e, k = entry(1)
    tc = X._dt(e["trigger_close_utc"])
    m = {PAIR: upto(k, tc)}
    first = X.process_market(m, [], tc)
    assert first and X.process_market(m, [], tc + timedelta(minutes=5)) == first
    assert X.process_market(m, [], tc + timedelta(minutes=25)) == []


def test_observe_mode_and_filters_stay_silent(env, monkeypatch):
    e, k = entry(1)
    tc = X._dt(e["trigger_close_utc"])
    monkeypatch.setattr(cfg, "ICT4_MODE", "observe")
    assert X.process_market({PAIR: upto(k, tc)}, [], tc) == []
    assert X._load()["sent"][e["key"]] == "observe"


def test_news_blocks_entry():
    from types import SimpleNamespace as N
    e, k = entry(1)
    news = [N(impact="HIGH", currency="USD", title="CPI", dt_utc=X._dt(e["trigger_close_utc"]))]
    x = next(x for x in X.evaluate(PAIR, k["M15"], k["H1"], k["H4"], k["D1"], news) if x["key"] == e["key"])
    assert "news" in x["rejects"]


def test_bot_delivery_acknowledges_only_after_send(env, monkeypatch):
    import bot
    e, k = entry(1)
    tc = X._dt(e["trigger_close_utc"])
    real = X.process_market
    monkeypatch.setattr(X, "process_market", lambda m, ev, news_ok=True: real(m, [], tc, news_ok=news_ok))
    monkeypatch.setattr(bot.newsmod, "load_events", lambda: [])
    ok = {"v": False}

    async def photo(*a, **kw):
        if not ok["v"]:
            raise RuntimeError("telegram")
    monkeypatch.setattr(bot, "_photo_with_text", photo)
    m = {PAIR: upto(k, tc)}
    assert asyncio.run(bot._deliver_ict_models(None, 1, m)) == 0
    assert not X._load()["active"]
    ok["v"] = True
    assert asyncio.run(bot._deliver_ict_models(None, 1, m)) == 1
    assert e["key"] in X._load()["active"]


def test_backtest_uses_the_same_rules():
    k = market(3)
    rows = X.backtest(PAIR, k["M15"], k["H1"], k["H4"])
    assert any(r["event"] and r["event"]["model"] == 3 for r in rows)
    assert "Модель 3" in X.backtest_report(rows) and X.backtest_csv(rows).startswith(b"symbol,model")
