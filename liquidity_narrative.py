"""Draw-on-liquidity narrative built on the shared liquidity map. Internal only."""
from dataclasses import dataclass, asdict
import liquidity_map
from analysis import closed_candles
@dataclass(frozen=True)
class LiquidityNarrative:
    direction:int; target_side:str; level:float; source:str; timeframe:str; status:str; distance_atr:float; confidence:int; obstacles:tuple=(); consumed:int=0; hierarchy:str="LOCAL"; post_event:str="UNTOUCHED"
    def as_dict(self): return asdict(self)
def analyze_symbol(symbol,by_tf,direction):
    direction=1 if direction in (1,'LONG') else -1 if direction in (-1,'SHORT') else 0
    if not direction:return None
    wanted='BSL' if direction>0 else 'SSL'
    pools=[p for p in liquidity_map.build_map(symbol,by_tf) if p.side==wanted and p.status in ('intact','approached')]
    if pools and getattr(__import__('config'),'STAGE70_DOL_AHEAD_ONLY',True):
        # Stage70 (класс Stage59/turtle): «intact» видит только окно 16 M15;
        # старый хай, пройденный раньше, оставался «целью» LONG ниже цены —
        # 7.6% целей на реплее, все с уверенностью ≥60 (+2 Master, +1 брифинг, +2 Echo).
        from analysis import closed_candles
        ref=(closed_candles((by_tf or {}).get('M15') or [],15) or closed_candles((by_tf or {}).get('H1') or [],60) or [None])[-1]
        if ref is not None:
            px=float(ref.close)
            pools=[p for p in pools if (p.level>=px if direction>0 else p.level<=px)]
    if not pools:return None
    # Prefer ranked external/session-like pools, but penalize very remote targets.
    p=max(pools,key=lambda x:(x.rank*2-min(x.distance_atr,6),-x.distance_atr))
    confidence=max(35,min(90,48+p.rank*6-int(max(0,p.distance_atr-1)*4)))
    obstacles=tuple(f'{q.side}:{q.source}:{q.timeframe}' for q in sorted(liquidity_map.build_map(symbol,by_tf),key=lambda x:x.distance_atr) if q.status in ('intact','approached') and q.side!=wanted and q.distance_atr < p.distance_atr)[:3]
    consumed=sum(1 for q in liquidity_map.build_map(symbol,by_tf) if q.side==wanted and q.status in ('swept','reclaimed','invalidated'))
    return LiquidityNarrative(direction,wanted,p.level,p.source,p.timeframe,p.status,round(p.distance_atr,3),confidence,obstacles,consumed,getattr(p,"hierarchy","LOCAL"),getattr(p,"post_event","UNTOUCHED"))
def describe(x):
    if not x:return 'Draw on Liquidity: данных недостаточно'
    return f"Draw on Liquidity: {x.target_side} {x.level:.5f} · {x.source} {x.timeframe} · {x.distance_atr:.2f} ATR · {x.hierarchy} · {x.post_event} · {x.confidence}% · препятствий {len(x.obstacles)} · снято {x.consumed}"
