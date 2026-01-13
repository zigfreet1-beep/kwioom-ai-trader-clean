from typing import List, Dict, Optional
from datetime import datetime, timedelta
import json
import time
import requests

from kiwoom_client import KiwoomClient

# 실제 sheet_client.py 함수 이름에 맞게 조정 필요
from sheet_client import (
    append_candidates_to_sheet,        # 예: appendcandidatestosheet
    append_trades_to_sheet,           # 예: appendtradestosheet
    get_recommend_rows,               # 예: getrecommendrows
    update_recommend_rows,            # 예: updaterecommendrows
    append_sim_results_to_sheet,      # 예: appendsimresultstosheet
    calculate_and_write_trade_stats,  # 예: calculateandwritetradestats
    update_candidates_with_n8n_results,  # 예: updatecandidateswithn8nresults
    update_scores_to_AK_AM,           # 예: updatescorestoAKAM
    sort_specific_rows_by_AM_desc,    # 예: sortspecificrowsbyAMdesc
)

TITLE = "kiwoom_main"

CONFIG: Dict[str, Dict[str, Dict[str, float]]] = {
    "SCALP": {
        "LOW": {"tppct": 1.5, "slpct": 3.0, "protectpct": 1.0},
        "HIGH": {"tppct": 2.5, "slpct": 2.0, "protectpct": 1.0},
    },
    "MADI": {
        "LOW": {"tppct": 3.5, "slpct": 4.0, "protectpct": 2.5},
        "HIGH": {"tppct": 5.0, "slpct": 3.0, "protectpct": 3.0},
    },
    "TREND": {
        "LOW": {"tppct": 3.5, "slpct": 4.0, "protectpct": 2.5},
        "HIGH": {"tppct": 5.0, "slpct": 3.0, "protectpct": 3.0},
    },
}

DEFAULTSTRATEGYTYPE = "TREND"


def classify_price_group(price: float) -> str:
    try:
        if price >= 100000:
            return "HIGH"
        return "LOW"
    except Exception:
        return "LOW"


def is_up_trend(trend_state: str) -> bool:
    return trend_state in ("UPTREND", "EARLYUP")


def is_down_trend(trend_state: str) -> bool:
    return trend_state in ("DOWNTREND", "EARLYDOWN")


def is_good_long_zone(price_zone: str) -> bool:
    return price_zone in ("nearlow", "mid")


def is_bad_long_zone(price_zone: str) -> bool:
    return price_zone in ("nearhigh", "boxtop", "outofbox")


# === 블록 6: 단타 필터 v1 (SCALP) 관련 ===
def is_scalp_feasible(
    open_price: float,
    high_price: float,
    low_price: float,
    current_price: float,
    target_return: float = 0.015,
    high_buffer: float = 0.005,
) -> bool:
    if current_price <= 0 or high_price <= 0:
        return False

    target_price = current_price * (1.0 + target_return)
    max_reasonable_exit = high_price * (1.0 - high_buffer)

    feasible = target_price <= max_reasonable_exit

    print(
        "SCALP_FILTER",
        f"O={open_price} H={high_price} L={low_price} C={current_price}",
        f"target_r={target_return:.3f}",
        f"target_price_int={int(round(target_price))}",
        f"max_exit_int={int(round(max_reasonable_exit))}",
        f"feasible={feasible}",
    )
    return feasible


def should_buy_scalp(cand: Dict, config: Dict) -> bool:
    price = cand.get("price", 0)
    day_high = cand.get("high", 0)
    day_low = cand.get("low", 0)
    day_open = cand.get("open", price)

    price_group = cand.get("price_group") or classify_price_group(price)

    if price_group == "LOW":
        r = 0.015
    else:
        r = 0.02

    feasible = is_scalp_feasible(
        open_price=day_open,
        high_price=day_high,
        low_price=day_low,
        current_price=price,
        target_return=r,
        high_buffer=0.005,
    )

    print(
        "SHOULD_BUY_SCALP",
        f"code={cand.get('code')} name={cand.get('name')}",
        f"stype={cand.get('strategy_type')} pgroup={price_group}",
        f"price={price} high={day_high} low={day_low}",
        f"target_r={r}",
        f"feasible={feasible}",
    )

    if not feasible:
        cand["scalp_reason"] = "SCALP_FILTER_FAIL"
        return False

    cand["scalp_reason"] = "SCALP_FILTER_OK"
    return True


def calc_ma_values(values: List[int], window: int) -> float:
    vals = [v for v in values if v > 0]
    if len(vals) < window:
        return 0.0
    return sum(vals[-window:]) / window


def get_intraday_features_30m(client: KiwoomClient, code: str) -> Dict[str, object]:
    try:
        candles = client.get_30m_candles(code, count=60)
    except Exception as e:
        print("MTF_30M_ERROR", "30", code, repr(e))
        return {"intraday_trend_state_30m": "UNKNOWN", "intraday_30m_ok_for_long": True}

    if not candles:
        print("MTF_30M_EMPTY", "30", code)
        return {"intraday_trend_state_30m": "UNKNOWN", "intraday_30m_ok_for_long": True}

    closes = [c.get("close", 0) for c in candles]
    ma_short = calc_ma_values(closes, 3)
    ma_long = calc_ma_values(closes, 10)

    if ma_short > 0 and ma_long > 0:
        if ma_short > ma_long:
            state = "UP"
        elif ma_short < ma_long:
            state = "DOWN"
        else:
            state = "NEUTRAL"
    else:
        state = "UNKNOWN"

    ok_for_long = state == "UP"

    print(
        "MTF_30M",
        f"code={code}",
        f"ma_short3={ma_short:.2f}",
        f"ma_long10={ma_long:.2f}",
        f"state={state}",
        f"ok_for_long={ok_for_long}",
    )

    return {"intraday_trend_state_30m": state, "intraday_30m_ok_for_long": ok_for_long}


def get_intraday_features_3m(client: KiwoomClient, code: str) -> Dict[str, object]:
    try:
        candles = client.get_3m_candles(code, count=30)
    except Exception as e:
        print("MTF_3M_ERROR", "3", code, repr(e))
        return {"intraday_pullback_3m": "UNKNOWN", "intraday_3m_ok_for_entry": True}

    if not candles:
        print("MTF_3M_EMPTY", "3", code)
        return {"intraday_pullback_3m": "UNKNOWN", "intraday_3m_ok_for_entry": True}

    recent = candles[-5:] if len(candles) >= 5 else candles
    highs = [c.get("high", 0) for c in recent]
    closes = [c.get("close", 0) for c in recent]

    if not highs or not closes:
        return {"intraday_pullback_3m": "UNKNOWN", "intraday_3m_ok_for_entry": True}

    recent_high = max(highs)
    current = closes[-1]

    if recent_high <= 0 or current <= 0:
        return {"intraday_pullback_3m": "UNKNOWN", "intraday_3m_ok_for_entry": True}

    drawdown_pct = (current / recent_high - 1.0) * 100.0

    if -5.0 <= drawdown_pct <= -1.0:
        state = "PULLBACK_OK"
        ok_entry = True
    elif drawdown_pct >= 0.0:
        state = "OVERHEATED"
        ok_entry = False
    else:
        state = "NONE"
        ok_entry = False

    print(
        "MTF_3M",
        f"code={code}",
        f"recenthigh={recent_high}",
        f"current={current}",
        f"ddpct={drawdown_pct:.2f}",
        f"state={state}",
        f"ok_entry={ok_entry}",
    )

    return {"intraday_pullback_3m": state, "intraday_3m_ok_for_entry": ok_entry}


def calc_ma_closes(closes: List[int], window: int) -> float:
    vals = [c for c in closes if c > 0]
    if len(vals) < window:
        return 0.0
    return sum(vals[-window:]) / window


def calc_return(closes: List[int], days: int) -> float:
    vals = [c for c in closes if c > 0]
    if len(vals) <= days:
        return 0.0
    today = vals[-1]
    past = vals[-1 - days]
    if past <= 0:
        return 0.0
    return (today / past - 1.0) * 100.0


def calc_drawdown_from_recent_high(closes: List[int], window: int = 10) -> float:
    vals = [c for c in closes if c > 0]
    if not vals:
        return 0.0
    recent = vals[-window:] if len(vals) >= window else vals
    recent_high = max(recent)
    today = vals[-1]
    if recent_high <= 0:
        return 0.0
    return (today / recent_high - 1.0) * 100.0


def calc_stop_and_target(
    price: float,
    ma20: float,
    closes: List[int],
    strategy_type: str,
    price_group: str,
) -> Dict[str, int]:
    valid_closes = [c for c in closes if c > 0]
    if not valid_closes or price <= 0:
        return {"stop_loss": 0, "target_price": 0}

    recent = valid_closes[-20:] if len(valid_closes) >= 20 else valid_closes
    recent_low = min(recent)
    prev_high = max(recent)

    if ma20 > 0 and price >= ma20:
        base_support = max(recent_low, ma20)
    else:
        base_support = recent_low if recent_low > 0 else (ma20 if ma20 > 0 else price)

    stop_support_price = base_support * 0.99

    stype = strategy_type if strategy_type in CONFIG else DEFAULTSTRATEGYTYPE
    pgroup = price_group if price_group in ("LOW", "HIGH") else classify_price_group(price)
    group_cfg = CONFIG.get(stype, CONFIG[DEFAULTSTRATEGYTYPE]).get(
        pgroup, CONFIG[DEFAULTSTRATEGYTYPE]["LOW"]
    )

    sl_pct = group_cfg.get("slpct", 4.0) / 100.0
    tp_pct = group_cfg.get("tppct", 4.0) / 100.0

    pct_stop_price = price * (1.0 - sl_pct)
    stop_loss = max(stop_support_price, pct_stop_price)

    target1_raw = prev_high if prev_high > 0 else price * (1.0 + tp_pct)
    target1_min = price * (1.0 + tp_pct)
    target1 = max(target1_raw, target1_min)

    wave_len = max(price - recent_low, 0)
    target2_raw = price + wave_len
    target2_cap = price * 1.35
    target2 = min(target2_raw, target2_cap)

    target_price = min(target2, max(target1, target1_min))

    print(
        "STOP_TARGET",
        f"stype={stype} pgroup={pgroup}",
        f"price={price}",
        f"tp_pct={group_cfg.get('tppct')} sl_pct={group_cfg.get('slpct')}",
        f"stoploss_int={int(round(stop_loss))}",
        f"targetprice_int={int(round(target_price))}",
    )

    return {"stop_loss": int(round(stop_loss)), "target_price": int(round(target_price))}


# =======================================
#   1차 필터: 상위 80개 후보 필터링
#   - LIVE용 : ETF/ETN, 초대형주만 제거
#   - SIM용  : + 가격밴드, KOSPI 8만원 컷
# =======================================

def filter_candidates_basic_live(cands: List[Dict]) -> List[Dict]:
    """실전 스캔용 기본 필터.
    - ETF/ETN/지수/상품 제거
    - 초대형 대표주 제거
    - 가격 밴드는 건드리지 않음
    """
    if not cands:
        return []

    etf_etn_keywords = [
        "KODEX",
        "TIGER",
        "KINDEX",
        "KOSEF",
        "ACE",
        "HANARO",
        "SOL",
        "KBSTAR",
        "RISE",
        "ETF",
        "ETN",
        "INDEX",
        "SP",
        "NASDAQ",
    ]
    fund_like_keywords = ["PLUS", "K", "K200", "WTI"]

    def is_product_like_fund_or_etf(name: str) -> bool:
        if not name:
            return False
        upper = name.upper()
        if any(k in upper for k in etf_etn_keywords):
            return True
        if any(k in name for k in fund_like_keywords):
            return True
        return False

    large_cap_codes = ["005930", "000660", "035420", "051910", "373220"]

    filtered: List[Dict] = []
    for c in cands:
        code = str(c.get("code", ""))
        name = c.get("name", "")
        price = c.get("price", 0)
        market = c.get("market", "")

        # 1) ETF/ETN/지수/해외지수 등 상품성 종목 제거
        if is_product_like_fund_or_etf(name):
            continue

        # 2) 초대형 대표주 제거
        if code in large_cap_codes:
            continue

        c["code"] = code.zfill(6)
        c.setdefault("pattern", "")
        c.setdefault("auto_buy_score", 0)
        filtered.append(c)

    # 거래대금 내림차순 정렬
    filtered.sort(key=lambda x: x.get("trade_value", 0), reverse=True)
    return filtered


def filter_candidates_basic_sim(cands: List[Dict]) -> List[Dict]:
    """시뮬레이션용 필터.
    - LIVE 기본 필터 통과한 뒤
    - 가격 밴드(1만~30만), KOSPI 8만 이상 컷까지 추가 적용
    """
    base = filter_candidates_basic_live(cands)
    if not base:
        return []

    filtered: List[Dict] = []
    for c in base:
        code = str(c.get("code", ""))
        price = c.get("price", 0)
        market = c.get("market", "")

        # 3) KOSPI에서 8만원 이상 고가주 제거 (시뮬 전용)
        if market == "KOSPI" and price >= 80000:
            continue

        # 4) 전체 가격 밴드 1만 ~ 30만 (시뮬 전용)
        if not (10000 <= price <= 300000):
            continue

        filtered.append(c)

    filtered.sort(key=lambda x: x.get("trade_value", 0), reverse=True)
    return filtered


def get_filtered_top_n(
    client: KiwoomClient,
    target_n: int = 30,
    pool_size: int = 80,
    mode: str = "live",
) -> List[Dict]:
    raw_list = client.get_top_by_trade_value("000", "0", pool_size)
    print("SCAN_POOLSIZE", pool_size, len(raw_list))

    if mode == "sim":
        filtered = filter_candidates_basic_sim(raw_list)
    else:
        filtered = filter_candidates_basic_live(raw_list)

    if len(filtered) > target_n:
        return filtered[:target_n]
    return filtered


def init_strategy_meta(c: Dict) -> None:
    c.setdefault("strategy_type", "TREND")
    c.setdefault("entry_mode", "CONFIRMATION")
    c.setdefault("daily_entry_zone", c.get("daily_price_zone"))
    c.setdefault("scenario_tag", "S1S5")
    c.setdefault("risk_reward_type", "TREND45P")
    c.setdefault("stop_type", "PCTLEVEL")
    c.setdefault("session_mode", "FULLMODE")
    c.setdefault("position_size_group", "MEDIUM")
    c.setdefault("afvl_pattern", "NONE")
    c.setdefault("multitf_alignment", "")


def build_candidate_for_code(client: KiwoomClient, base: Dict) -> Dict:
    code = base.get("code")
    name = base.get("name")

    print("---", code, name)

    if not code:
        base["ma5"] = 0.0
        base["ma10"] = 0.0
        base["ma20"] = 0.0
        base["ma60"] = 0.0
        base["ma5_slope"] = 0.0
        base["ret5"] = 0.0
        base["ret10"] = 0.0
        base["drawdown_recent"] = 0.0
        base["volume"] = 0
        base["stop_loss"] = 0
        base["target_price"] = 0
        base["high"] = 0
        base["low"] = 0
        base.setdefault("pattern", "")
        base.setdefault("auto_buy_score", 0)
        print("--- EMPTY_BASE", base)
        return base

    try:
        print("get_daily_candles", code)
        candles = client.get_daily_candles(code, 60)
        print("len(candles)", len(candles))
    except Exception as e:
        print("get_daily_candles_error", code, repr(e))
        base["ma5"] = 0.0
        base["ma10"] = 0.0
        base["ma20"] = 0.0
        base["ma60"] = 0.0
        base["ma5_slope"] = 0.0
        base["ret5"] = 0.0
        base["ret10"] = 0.0
        base["drawdown_recent"] = 0.0
        base["volume"] = 0
        base["stop_loss"] = 0
        base["target_price"] = 0
        base["high"] = 0
        base["low"] = 0
        base.setdefault("pattern", "")
        base.setdefault("auto_buy_score", 0)
        print("buildcandidate_fallback", base)
        return base

    if not candles:
        base["ma5"] = 0.0
        base["ma10"] = 0.0
        base["ma20"] = 0.0
        base["ma60"] = 0.0
        base["ma5_slope"] = 0.0
        base["ret5"] = 0.0
        base["ret10"] = 0.0
        base["drawdown_recent"] = 0.0
        base["volume"] = 0
        base["stop_loss"] = 0
        base["target_price"] = 0
        base["high"] = 0
        base["low"] = 0
        base.setdefault("pattern", "")
        base.setdefault("auto_buy_score", 0)
        print("buildcandidate_no_candles", base)
        return base

    closes = [d.get("close", 0) for d in candles]
    volumes = [d.get("volume", 0) for d in candles]

    ma5 = calc_ma_closes(closes, 5)
    ma10 = calc_ma_closes(closes, 10)
    ma20 = calc_ma_closes(closes, 20)
    ma60 = calc_ma_closes(closes, 60)

    if len(closes) >= 5:
        prev_closes_for_ma5 = closes[:-1]
        ma5_prev = calc_ma_closes(prev_closes_for_ma5, 5)
        ma5_slope = ma5 - ma5_prev
    else:
        ma5_prev = 0.0
        ma5_slope = 0.0

    ret5 = calc_return(closes, 5)
    ret10 = calc_return(closes, 10)
    drawdown_recent = calc_drawdown_from_recent_high(closes, window=10)
    today_volume = volumes[-1] if volumes else 0

    last_candle = candles[-1]
    day_high = last_candle.get("high", 0)
    day_low = last_candle.get("low", 0)
    day_open = last_candle.get("open", base.get("price", 0))

    base["ma5"] = round(ma5, 2)
    base["ma10"] = round(ma10, 2)
    base["ma20"] = round(ma20, 2)
    base["ma60"] = round(ma60, 2)
    base["ma5_slope"] = round(ma5_slope, 4)
    base["ret5"] = round(ret5, 2)
    base["ret10"] = round(ret10, 2)
    base["drawdown_recent"] = round(drawdown_recent, 2)
    base["volume"] = today_volume
    base["high"] = day_high
    base["low"] = day_low
    base["open"] = day_open

    strategy_type = base.get("strategy_type", DEFAULTSTRATEGYTYPE)
    price_group = classify_price_group(base.get("price", 0))
    base["price_group"] = price_group

    stop_target = calc_stop_and_target(
        price=base.get("price", 0),
        ma20=ma20,
        closes=closes,
        strategy_type=strategy_type,
        price_group=price_group,
    )
    base["stop_loss"] = stop_target["stop_loss"]
    base["target_price"] = stop_target["target_price"]

    base.setdefault("daily_trend_state", "UNKNOWN")
    base.setdefault("daily_price_zone", "UNKNOWN")
    base.setdefault("daily_uptrend_convergence", False)
    base.setdefault("daily_box_low_D", 0.0)
    base.setdefault("daily_box_high_D", 0.0)
    base.setdefault("daily_mid_D", 0.0)
    base["swing_long_ok_theoretical"] = False

    try:
        intraday_30m = get_intraday_features_30m(client, str(code))
        intraday_3m = get_intraday_features_3m(client, str(code))

        base["intraday_trend_state_30m"] = intraday_30m.get(
            "intraday_trend_state_30m", "UNKNOWN"
        )
        base["intraday_30m_ok_for_long"] = intraday_30m.get(
            "intraday_30m_ok_for_long", True
        )
        base["intraday_pullback_3m"] = intraday_3m.get("intraday_pullback_3m", "UNKNOWN")
        base["intraday_3m_ok_for_entry"] = intraday_3m.get("intraday_3m_ok_for_entry", True)

        base["multitf_alignment"] = (
            f"D_{base.get('daily_trend_state')}"
            f"_30M_{base.get('intraday_trend_state_30m')}"
            f"_3M_{base.get('intraday_pullback_3m')}"
        )

        print(
            "TF",
            f"30m_state={base['intraday_trend_state_30m']}",
            f"3m_pullback={base['intraday_pullback_3m']}",
            f"multitf_alignment={base['multitf_alignment']}",
        )
    except Exception as e:
        print("TF_ERROR", repr(e))
        base.setdefault("intraday_trend_state_30m", "UNKNOWN")
        base.setdefault("intraday_30m_ok_for_long", True)
        base.setdefault("intraday_pullback_3m", "UNKNOWN")
        base.setdefault("intraday_3m_ok_for_entry", True)
        base.setdefault("multitf_alignment", "")

    base.setdefault("pattern", "")
    base.setdefault("auto_buy_score", 0)

    init_strategy_meta(base)

    print("STOPTARGET_RESULT", base["stop_loss"], base["target_price"])
    print("DAILY_OHLC", base["open"], base["high"], base["low"])
    print(
        "MA_INFO",
        f"ma5={base['ma5']}",
        f"ma10={base['ma10']}",
        f"ma20={base['ma20']}",
        f"ma60={base['ma60']}",
        f"ma5_slope={base['ma5_slope']}",
    )
    print(
        "PATTERN_INFO",
        f"pattern={base['pattern']}",
        f"auto_buy_score={base['auto_buy_score']}",
        f"daily_trend_state={base.get('daily_trend_state')}",
        f"daily_price_zone={base.get('daily_price_zone')}",
        f"strategy_type={base.get('strategy_type')}",
        f"price_group={base.get('price_group')}",
    )

    print("--- END", code, name)
    return base


def safe_float(x, default=None):
    try:
        if x is None or x == "":
            return default
        return float(x)
    except Exception:
        return default


def calc_tech_score(c: Dict) -> float:
    price = c.get("price", 0) or 0
    ma20 = c.get("ma20", 0.0) or 0.0
    ma60 = c.get("ma60", 0.0) or 0.0
    ret5 = c.get("ret5", 0.0) or 0.0
    ret10 = c.get("ret10", 0.0) or 0.0
    dd = c.get("drawdown_recent", 0.0) or 0.0
    volume = c.get("volume", 0) or 0
    trade_value = c.get("trade_value", 0) or 0

    score = 0.0

    if ma20 > 0 and ma60 > 0:
        if price >= ma20 and ma20 >= ma60:
            score += 3
        elif price >= ma20 and ma20 < ma60:
            score += 2
        elif price >= ma60 and ma20 < ma60:
            score += 1
        else:
            score -= 3

    if dd <= -25:
        score += 2
    elif -25 < dd <= -10:
        score += 2
    elif -10 < dd <= -3:
        score += 1
    elif dd > 5:
        score -= 2

    if ret5 > 25 or ret10 > 40:
        score -= 3
    if ret5 < -20 and ret10 < -30:
        score -= 1

    if trade_value > 800000:
        score += 1
    if volume > 1000000:
        score += 1
    elif volume < 200000:
        score -= 1

    if abs(ret10) > 5:
        score -= 1

    return score


def calc_fundamental_score(c: Dict) -> float:
    per = safe_float(c.get("per"), None)
    pbr = safe_float(c.get("pbr"), None)
    roe = safe_float(c.get("roe"), None)
    mcap = safe_float(c.get("market_cap"), None)
    debt = safe_float(c.get("debt_ratio"), None)

    score = 0.0

    if per is not None and per > 0:
        if 8 <= per <= 20:
            score += 2.0
        elif 20 < per <= 40:
            score += 1.0
        elif per >= 80:
            score -= 1.0

    if pbr is not None and pbr > 0:
        if pbr <= 2:
            score += 1.0
        elif pbr >= 5:
            score -= 1.0

    if roe is not None:
        if roe >= 15:
            score += 3.0
        elif 8 <= roe < 15:
            score += 2.0
        elif 0 < roe < 8:
            score += 1.0
        elif roe < 0:
            score -= 2.0

    if mcap is not None and mcap > 0:
        if mcap < 5000:
            score -= 1.0

    if debt is not None and debt > 0:
        if debt <= 200:
            score += 1.0
        elif debt >= 400:
            score -= 1.0

    return score


def calc_n8n_score(c: Dict) -> float:
    financial = safe_float(c.get("financial_score"), 0.0)
    volatility = safe_float(c.get("volatility_score"), 0.0)
    risk = safe_float(c.get("disclosure_risk"), 0.0)
    per = safe_float(c.get("Final_PER"), None)
    pbr = safe_float(c.get("Final_PBR"), None)

    if risk is not None and risk >= 0.8:
        return -999.0
    if financial is not None and financial <= 0.2:
        return -999.0

    score = 0.0

    if financial is not None:
        if financial >= 0.6:
            score += 2
        elif financial >= 0.4:
            score += 1
        elif financial <= 0.3:
            score -= 1

    if volatility is not None:
        if volatility <= 0.4:
            score += 1
        elif volatility >= 0.8:
            score -= 2

    if risk is not None:
        if risk <= 0.4:
            score += 1
        elif risk >= 0.7:
            score -= 3

    if per is not None and per > 0:
        if per <= 30:
            score += 1
        elif per >= 80:
            score -= 1

    if pbr is not None and pbr > 0:
        if pbr >= 5:
            score -= 1

    return score


def calc_total_score(c: Dict) -> float:
    tech = calc_tech_score(c)
    fundamental = calc_fundamental_score(c)
    n8n = calc_n8n_score(c)

    c["tech_score"] = round(tech, 2)
    c["fundamental_score"] = round(fundamental, 2)
    c["n8n_score"] = round(n8n, 2)
    return tech + fundamental + n8n


def score_and_pick_top_k(
    candidates: List[Dict], n8n_results: List[Dict], top_k: int = 10
) -> List[Dict]:
    n8n_map: Dict[str, Dict] = {}
    for r in n8n_results:
        code = str(r.get("code") or r.get("stockCode") or "")
        if not code:
            continue
        n8n_map[code.zfill(6)] = r

    scored: List[Dict] = []
    for c in candidates:
        code = str(c.get("code", "")).zfill(6)
        c["code"] = code
        nr = n8n_map.get(code, {})

        for key in [
            "Final_PER",
            "Final_PBR",
            "financial_score",
            "volatility_score",
            "disclosure_risk",
            "final_market_cap",
            "final_roe",
        ]:
            if key in nr:
                c[key] = nr.get(key)

        total = calc_total_score(c)
        c["total_score"] = round(total, 2)
        scored.append(c)

    scored.sort(key=lambda x: x.get("total_score", -9999), reverse=True)
    return scored[:top_k]


def send_to_n8n_and_update_sheet(candidates: List[Dict]) -> List[Dict]:
    # kiwoom_auto_trader.py에 정의된 함수 이름에 맞춤
    from kiwoom_auto_trader import send_to_n8n

    for c in candidates:
        code = c.get("code")
        if not code:
            continue
        _ = str(code).zfill(6)

    try:
        resp_text = send_to_n8n(candidates, top5=None)
    except Exception as e:
        print("n8n_send_error", repr(e))
        return []

    if not resp_text:
        print("n8n_empty_response")
        return []

    try:
        n8n_results = json.loads(resp_text)
        if isinstance(n8n_results, dict):
            n8n_results = n8n_results.get("results", [])
    except Exception as e:
        print("n8n_json_error", repr(e))
        return []

    if not n8n_results:
        print("n8n_no_results")
        return []

    print("n8n_results_count", len(n8n_results))

    try:
        update_candidates_with_n8n_results(n8n_results)
    except Exception as e:
        print("n8n_update_sheet_error", repr(e))

    return n8n_results


REPORT_WEBHOOK_URL = "https://zigfreet.app.n8n.cloud/webhook/swing-report"


def build_ai_swing_summary(toplist: List[Dict]) -> str:
    if not toplist:
        return ""

    parts: List[str] = []
    parts.append(
        '<div style="font-size:13px; line-height:1.4; color:#222;">'
        '<p style="margin:4px 0 2px 0; font-weight:bold;">[스윙 Top10 요약]</p>'
        '<p style="margin:0 0 2px 0;">가격·거래대금·레벨·MTF를 종합한 AI 스윙 스캐너 결과입니다.</p>'
        '<p style="margin:0 0 4px 0;">(20/60·최근 수익률·조정폭·레벨·MTF까지 반영)</p>'
        '<p style="margin:4px 0 2px 0; font-weight:bold;">[개별 종목]</p>'
    )

    for idx, c in enumerate(toplist, start=1):
        name = c.get("name", "")
        code = c.get("code", "")
        price = c.get("price", 0)
        tv = c.get("trade_value", 0)
        vol = c.get("volume", 0)
        ret5 = c.get("ret5", 0.0)
        ret10 = c.get("ret10", 0.0)
        dd = c.get("drawdown_recent", 0.0)
        ma20 = c.get("ma20", 0.0)
        ma60 = c.get("ma60", 0.0)
        stop = c.get("stop_loss", 0)
        target = c.get("target_price", 0)
        mtf_align = c.get("multitf_alignment", "")
        intraday_30m_state = c.get("intraday_trend_state_30m", "UNKNOWN")
        intraday_pullback_3m = c.get("intraday_pullback_3m", "UNKNOWN")

        parts.append(
            '<div style="margin:4px 0; padding:4px 6px; border:1px solid #ddd; border-radius:4px;">'
            f'<div style="font-weight:bold; margin-bottom:1px; line-height:1.3;">{idx}. {name} ({code})</div>'
            f'<div style="font-size:12px; color:#555; margin-bottom:1px; line-height:1.3;">20/60 및 최근 모멘텀·레벨·MTF 기반 스윙 후보</div>'
            f'<div style="font-size:12px; margin-bottom:0; line-height:1.3;">가격: {price:,}, 거래대금: {tv:,}, 거래량: {vol:,}</div>'
            f'<div style="font-size:12px; margin-bottom:0; line-height:1.3;">5일 수익률: {ret5:.2f}%, 10일 수익률: {ret10:.2f}%, 최근 조정: {dd:.2f}%</div>'
            f'<div style="font-size:12px; margin-bottom:0; color:#555; line-height:1.3;">20일선: {ma20:.2f}, 60일선: {ma60:.2f}</div>'
            f'<div style="font-size:12px; margin-bottom:0; color:#555; line-height:1.3;">손절: {stop:,}, 목표: {target:,}</div>'
            f'<div style="font-size:12px; margin-bottom:0; color:#555; line-height:1.3;">MTF: {mtf_align} (30M={intraday_30m_state}, 3M={intraday_pullback_3m})</div>'
            '<div style="font-size:12px; line-height:1.4; margin-top:2px;">'
            '<span style="font-weight:bold;">AI 코멘트:</span><br>'
            '20/60 상방 배열, 최근 조정폭 및 레벨/MTF까지 고려한 스윙 시나리오 후보입니다.'
            '</div>'
            '</div>'
        )

    parts.append("</div>")
    return "".join(parts)


def send_top10_to_report_webhook(top10: List[Dict]) -> None:
    if not REPORT_WEBHOOK_URL or not top10:
        return

    payload = {
        "timestamp": int(time.time()),
        "source": "kiwoom",
        "candidates": top10,
        "ai_swing_summary": build_ai_swing_summary(top10),
    }

    try:
        print("n8n Webhook Top10")
        print("URL:", REPORT_WEBHOOK_URL)
        print("count:", len(top10))
        resp = requests.post(REPORT_WEBHOOK_URL, json=payload, timeout=15)
        print("status:", resp.status_code)
        try:
            print("body:", resp.text[:500])
        except Exception:
            pass
    except Exception as e:
        print("report_webhook_error", repr(e))


# ================================
#   should_buy 분리: LIVE / SIM
# ================================

def should_buy_live(cand: Dict, top_candidates: List[Dict]) -> bool:
    """실전 스캔용: 조건 완화 버전."""
    price = cand.get("price", 0)
    trade_value = cand.get("trade_value", 0)
    volume = cand.get("volume", 0)
    ma20 = cand.get("ma20", 0.0)
    ma60 = cand.get("ma60", 0.0)
    ret5 = cand.get("ret5", 0.0)
    ret10 = cand.get("ret10", 0.0)
    drawdown = cand.get("drawdown_recent", 0.0)

    # 기본 유효성
    if price <= 0 or ma20 <= 0 or ma60 <= 0:
        return False

    # 가격 밴드 약간 넓게 (기존과 동일)
    if price < 5000 or price > 200000:
        return False

    # 거래대금/거래량 하한 완화: 300 → 200, 200k → 150k
    if trade_value < 200:
        return False
    if volume < 150000:
        return False

    # MA 구조: price >= ma20는 유지
    if not (price >= ma20):
        return False

    # 조정 구간 완화: [-35, +8] 범위
    if not (-35.0 <= drawdown <= 8.0):
        return False

    # 과열 기준 완화: ret5 ≤ 30, ret10 ≤ 50
    if ret5 > 30.0:
        return False
    if ret10 > 50.0:
        return False

    trend = cand.get("daily_trend_state", "UNKNOWN")
    zone = cand.get("daily_price_zone", "UNKNOWN")

    swing_ok = is_up_trend(trend) and is_good_long_zone(zone)
    swing_bad = is_down_trend(trend) or is_bad_long_zone(zone)

    if swing_bad:
        cand.setdefault("buy_reason", "LEVEL_BAD_ZONE")
        print(
            "LEVEL_BLOCK_LIVE",
            f"code={cand.get('code')} name={cand.get('name')}",
            f"trend={trend} zone={zone}",
        )
        return False

    intraday_30m_state = cand.get("intraday_trend_state_30m", "UNKNOWN")
    intraday_pullback_3m = cand.get("intraday_pullback_3m", "UNKNOWN")
    intraday_30m_ok = cand.get("intraday_30m_ok_for_long", True)
    intraday_3m_ok = cand.get("intraday_3m_ok_for_entry", True)

    if intraday_30m_state == "DOWN":
        print(
            "MTF_30M_BLOCK_LIVE",
            f"code={cand.get('code')} name={cand.get('name')}",
            f"30m_state={intraday_30m_state} - block_long",
        )
        cand.setdefault("buy_reason", "MTF_30M_DOWN")
        return False

    if intraday_pullback_3m == "OVERHEATED":
        print(
            "MTF_3M_WARN_LIVE",
            f"code={cand.get('code')} name={cand.get('name')}",
            f"3m_pullback={intraday_pullback_3m} - warning_overheated",
        )

    print(
        "MTF_CHECK_LIVE",
        f"code={cand.get('code')} name={cand.get('name')}",
        f"swing_ok={swing_ok}",
        f"30m_state={intraday_30m_state} 30m_ok={intraday_30m_ok}",
        f"3m_pullback={intraday_pullback_3m} 3m_ok={intraday_3m_ok}",
    )

    stype = cand.get("strategy_type", DEFAULTSTRATEGYTYPE)

    if stype == "SCALP":
        if not should_buy_scalp(cand, CONFIG):
            cand.setdefault("buy_reason", cand.get("scalp_reason", "SCALP_FILTER_FAIL"))
            return False
        cand.setdefault("buy_reason", cand.get("scalp_reason", "SCALP_FILTER_OK"))
        return True

    if swing_ok:
        cand.setdefault("buy_reason", f"SWING_OK_{trend}_{zone}")
    else:
        cand.setdefault("buy_reason", "BASIC_FILTER_PASS")

    return True


def should_buy_sim(cand: Dict, top_candidates: List[Dict]) -> bool:
    """시뮬레이션용: 기존 빡센 조건 유지."""
    price = cand.get("price", 0)
    trade_value = cand.get("trade_value", 0)
    volume = cand.get("volume", 0)
    ma20 = cand.get("ma20", 0.0)
    ma60 = cand.get("ma60", 0.0)
    ret5 = cand.get("ret5", 0.0)
    ret10 = cand.get("ret10", 0.0)
    drawdown = cand.get("drawdown_recent", 0.0)

    if price <= 0 or ma20 <= 0 or ma60 <= 0:
        return False
    if price < 5000 or price > 200000:
        return False
    if trade_value < 300:
        return False
    if volume < 200000:
        return False
    if not (ma20 > 0 and ma60 > 0):
        return False
    if not (price >= ma20):
        return False
    if not (-30.0 <= drawdown <= 5.0):
        return False
    if ret5 > 25.0:
        return False
    if ret10 > 40.0:
        return False

    trend = cand.get("daily_trend_state", "UNKNOWN")
    zone = cand.get("daily_price_zone", "UNKNOWN")

    if is_down_trend(trend):
        print(
            "LEVEL_BLOCK_SIM",
            f"code={cand.get('code')} name={cand.get('name')}",
            f"trend={trend} zone={zone} - reject_downtrend",
        )
        return False

    swing_ok = is_up_trend(trend) and is_good_long_zone(zone)
    swing_bad = is_down_trend(trend) or is_bad_long_zone(zone)

    print(
        "LEVEL_EXP_SIM",
        f"code={cand.get('code')} name={cand.get('name')}",
        f"trend={trend} zone={zone}",
        f"swing_ok={swing_ok} swing_bad={swing_bad}",
    )

    intraday_30m_state = cand.get("intraday_trend_state_30m", "UNKNOWN")
    intraday_pullback_3m = cand.get("intraday_pullback_3m", "UNKNOWN")
    intraday_30m_ok = cand.get("intraday_30m_ok_for_long", True)
    intraday_3m_ok = cand.get("intraday_3m_ok_for_entry", True)

    if intraday_30m_state == "DOWN":
        print(
            "MTF_30M_BLOCK_SIM",
            f"code={cand.get('code')} name={cand.get('name')}",
            f"30m_state={intraday_30m_state} - block_long",
        )
        return False

    if intraday_pullback_3m == "OVERHEATED":
        print(
            "MTF_3M_BLOCK_SIM",
            f"code={cand.get('code')} name={cand.get('name')}",
            f"3m_pullback={intraday_pullback_3m} - block_overheated",
        )
        return False

    print(
        "MTF_CHECK_SIM",
        f"code={cand.get('code')} name={cand.get('name')}",
        f"swing_ok={swing_ok}",
        f"30m_state={intraday_30m_state} 30m_ok={intraday_30m_ok}",
        f"3m_pullback={intraday_pullback_3m} 3m_ok={intraday_3m_ok}",
    )

    stype = cand.get("strategy_type", DEFAULTSTRATEGYTYPE)

    if stype == "SCALP":
        if not should_buy_scalp(cand, CONFIG):
            cand.setdefault("buy_reason", cand.get("scalp_reason", "SCALP_FILTER_FAIL"))
            return False
        cand.setdefault("buy_reason", cand.get("scalp_reason", "SCALP_FILTER_OK"))
        return True

    if not swing_ok:
        cand.setdefault("buy_reason", "SWING_ZONE_OR_TREND_FAIL")
        return False

    cand.setdefault("buy_reason", f"SWING_OK_{trend}_{zone}")
    return True


# ================================
#   SELL 로직 (공통)
# ================================

def should_sell(position: Dict, cand: Dict) -> bool:
    price = cand.get("price")
    ma20 = cand.get("ma20")
    buy_price = position.get("buy_price")
    stop_price = position.get("stop_price")
    target_price = position.get("target_price")
    strategy_type = position.get("strategy_type", DEFAULTSTRATEGYTYPE)

    if price is None or buy_price is None:
        return False

    qty = position.get("qty", 0)
    initial_qty = position.get("initial_qty", qty)
    half_sold = position.get("half_sold", False)

    position.setdefault("initial_qty", initial_qty)
    position.setdefault("half_sold", half_sold)
    position.setdefault("sell_signal", "NONE")
    position.setdefault("sell_qty", 0)

    daily_box_low_D = cand.get("daily_box_low_D")
    daily_mid_D = cand.get("daily_mid_D")

    if daily_box_low_D is not None and daily_box_low_D > 0 and qty > 0:
        if price < daily_box_low_D:
            position["sell_signal"] = "FULL_STRUCT_BREAK"
            position["sell_qty"] = qty
            print(
                "SELL_STRUCT_LEVEL_BREAK",
                f"code={position.get('code')}",
                f"price={price}",
                f"boxlow={daily_box_low_D}",
                f"qty={qty}",
            )
            return True

    if daily_mid_D is not None and daily_mid_D > 0 and qty > 0:
        if price < daily_mid_D and not position.get("half_sold", False):
            half_qty = max(1, qty // 2)
            position["sell_signal"] = "PARTIAL_MID_BREAK"
            position["sell_qty"] = half_qty
            position["half_sold"] = True
            print(
                "SELL_STRUCT_MID_BREAK_PARTIAL",
                f"code={position.get('code')}",
                f"price={price}",
                f"midD={daily_mid_D}",
                f"qty={qty}",
                f"sellqty={half_qty}",
            )
            return True
        elif price < daily_mid_D:
            print(
                "SELL_STRUCT_MID_BREAK_OBSERVED",
                f"code={position.get('code')}",
                f"price={price}",
                f"midD={daily_mid_D}",
                f"half_sold={position.get('half_sold')}",
            )

    if stop_price is not None and stop_price > 0 and price <= stop_price and qty > 0:
        position["sell_signal"] = "FULL_STOP"
        position["sell_qty"] = qty
        print(
            "SELL_HIT_STOP",
            f"code={position.get('code')}",
            f"price={price}",
            f"stop={stop_price}",
            f"qty={qty}",
        )
        return True

    if target_price is not None and target_price > 0 and price >= target_price and qty > 0:
        position["sell_signal"] = "FULL_TARGET"
        position["sell_qty"] = qty
        print(
            "SELL_HIT_TARGET",
            f"code={position.get('code')}",
            f"price={price}",
            f"target={target_price}",
            f"qty={qty}",
        )
        return True

    if ma20 is not None and ma20 > 0 and qty > 0:
        profit_pct = (price / buy_price - 1.0) * 100.0
        price_group = classify_price_group(buy_price)

        stype = strategy_type if strategy_type in CONFIG else DEFAULTSTRATEGYTYPE
        group_cfg = CONFIG.get(stype, CONFIG[DEFAULTSTRATEGYTYPE]).get(
            price_group, CONFIG[DEFAULTSTRATEGYTYPE]["LOW"]
        )
        protect_pct = group_cfg.get("protectpct", 3.0)

        print(
            "SELL_PROTECT_CHECK",
            f"stype={stype} pgroup={price_group}",
            f"profitpct={profit_pct:.2f} protectpct={protect_pct}",
            f"price={price} ma20={ma20}",
        )

        if profit_pct >= protect_pct and price < ma20:
            position["sell_signal"] = "FULL_PROTECT"
            position["sell_qty"] = qty
            print(
                "SELL_PROTECT_TRIGGER",
                f"code={position.get('code')}",
                f"profitpct={profit_pct:.2f}",
                f"qty={qty}",
            )
            return True

    return False


# ================================
#   RUN: SCAN / SIMULATE / 기타
# ================================

def run_scanner_extra(extra_code: Optional[str] = None):
    print("kiwoom_main")
    client = KiwoomClient()
    if not client.login():
        print("로그인 실패")
        return

    # 실전: LIVE 모드
    candidates = get_filtered_top_n(client, target_n=30, pool_size=80, mode="live")
    print("초기 후보 수:", len(candidates))

    if extra_code:
        extra_code = str(extra_code).zfill(6)
        in_list = any(str(c.get("code")) == extra_code for c in candidates)
        if not in_list:
            try:
                print("extra_code", extra_code)
                extra_info = client.get_basic_info(extra_code)
                if extra_info:
                    extra_info["code"] = str(extra_info.get("code", extra_code)).zfill(6)
                    candidates.append(extra_info)
            except Exception as e:
                print("extra_code_error", extra_code, repr(e))

    for c in candidates:
        ret5 = c.get("ret5", 0.0) or 0.0
        tv = c.get("trade_value", 0) or 0
        if ret5 <= 10.0 and tv >= 1000000:
            c["strategy_type"] = "SCALP"
        else:
            c["strategy_type"] = "TREND"

    for c in candidates:
        try:
            funda = client.get_fundamental_0919(str(c.get("code", "")).zfill(6))
            if funda:
                c["per"] = funda.get("per")
                c["pbr"] = funda.get("pbr")
                c["eps"] = funda.get("eps")
                c["bps"] = funda.get("bps")
                c["roe"] = funda.get("roe")
                c["market_cap"] = funda.get("market_cap")
                c["debt_ratio"] = funda.get("debt_ratio")
        except Exception as e:
            print("0919 error", c.get("code"), repr(e))

    etf_keywords = ["KODEX", "TIGER", "KINDEX", "KOSEF", "ACE", "HANARO", "SOL", "KBSTAR", "RISE"]
    for c in candidates:
        name_upper = str(c.get("name", "")).upper()
        if any(k in name_upper for k in etf_keywords):
            c["per"] = None
            c["pbr"] = None
            c["roe"] = None
            c["market_cap"] = None
            c["debt_ratio"] = None

    valid_candidates: List[Dict] = []
    for idx, c in enumerate(candidates, start=1):
        print("---", idx, c.get("code"), c.get("name"), "stype", c.get("strategy_type"))
        build_candidate_for_code(client, c)
        if c.get("ma20", 0) <= 0 or c.get("ma60", 0) <= 0:
            print("skip_no_ma", c.get("code"), c.get("name"))
            continue

        buy_flag = should_buy_live(c, candidates)

        print(
            "SCAN",
            "code", c.get("code"),
            "name", c.get("name"),
            "price", c.get("price"),
            "ma5", c.get("ma5"),
            "ma10", c.get("ma10"),
            "ma20", c.get("ma20"),
            "ma60", c.get("ma60"),
            "dd", c.get("drawdown_recent"),
            "ret5", c.get("ret5"),
            "ret10", c.get("ret10"),
            "volume", c.get("volume"),
            "tv", c.get("trade_value"),
            "pattern", c.get("pattern"),
            "auto_buy_score", c.get("auto_buy_score"),
            "trend", c.get("daily_trend_state"),
            "zone", c.get("daily_price_zone"),
            "swingok", c.get("swing_long_ok_theoretical"),
            "strategy_type", c.get("strategy_type"),
            "price_group", c.get("price_group"),
            "stop_loss", c.get("stop_loss"),
            "target_price", c.get("target_price"),
            "should_buy", buy_flag,
        )

        if buy_flag:
            valid_candidates.append(c)

    candidates = valid_candidates
    print("최종 후보 수:", len(candidates))
    for c in candidates:
        print(c)

    if not candidates:
        print("SCAN 결과 없음.")
        print("SCAN_END")
        return

    append_candidates_to_sheet(candidates)

    print("send_to_n8n")
    n8n_results = send_to_n8n_and_update_sheet(candidates)
    print("send_to_n8n_done")

    if not n8n_results:
        print("SCAN n8n 결과 없음.")
        print("SCAN_END")
        return

    top10 = score_and_pick_top_k(candidates, n8n_results, top_k=10)
    print("SCAN_TOP10")
    for c in top10:
        print(
            c.get("code"),
            c.get("name"),
            c.get("total_score"),
            c.get("daily_trend_state"),
            c.get("daily_price_zone"),
            c.get("strategy_type"),
            c.get("price_group"),
            c.get("stop_loss"),
            c.get("target_price"),
        )

    updated_rows = update_scores_to_AK_AM(candidates)
    sort_specific_rows_by_AM_desc(updated_rows)

    from kiwoom_auto_trader import append_recommend_records

    trade_date_str = datetime.now().strftime("%Y-%m-%d")
    append_recommend_records(top10, trade_date_str)

    send_top10_to_report_webhook(top10)
    print("SCAN_END")


def run_simulation():
    print("simulate")
    client = KiwoomClient()
    if not client.login():
        print("로그인 실패")
        return

    # 시뮬: SIM 모드 (가격밴드 + KOSPI 8만 컷 적용)
    candidates = get_filtered_top_n(client, target_n=30, pool_size=80, mode="sim")
    print("초기 후보 수:", len(candidates))

    for c in candidates:
        ret5 = c.get("ret5", 0.0) or 0.0
        tv = c.get("trade_value", 0) or 0
        if ret5 <= 10.0 and tv >= 1000000:
            c["strategy_type"] = "SCALP"
        else:
            c["strategy_type"] = "TREND"

    today_str = datetime.today().strftime("%Y-%m-%d")
    sim_rows: List[List[str]] = []

    for idx, c in enumerate(candidates, start=1):
        print("--- SIM", idx, c.get("code"), c.get("name"), "stype", c.get("strategy_type"))
        build_candidate_for_code(client, c)

        buy_flag = should_buy_sim(c, candidates)
        print(
            "SIM_CHECK",
            "code", c.get("code"),
            "name", c.get("name"),
            "stype", c.get("strategy_type"),
            "price_group", c.get("price_group"),
            "stop_loss", c.get("stop_loss"),
            "target_price", c.get("target_price"),
            "should_buy", buy_flag,
        )

        if not buy_flag:
            print("should_buy=False, skip")
            continue

        entry_date = today_str
        code = c.get("code")
        name = c.get("name")
        entry_price = c.get("price", 0)
        stop_loss = c.get("stop_loss", 0)
        target_price = c.get("target_price", 0)
        reason = f"AI_should_buy_{c.get('strategy_type')}"

        row = [
            entry_date,   # 0
            code,         # 1
            name,         # 2
            entry_price,  # 3
            stop_loss,    # 4
            target_price, # 5
            reason,       # 6
            "",           # 7
            "",           # 8
            "",           # 9
            "",           # 10
            "",           # 11
            "",           # 12
            "",           # 13 exit_price
            "",           # 14 exit_date
            "",           # 15 max_favor
            "",           # 16 max_adverse
            "",           # 17 holding_days
            "",           # 18 pnl_pct
        ]

        sim_rows.append(row)
        print("SIM row", row)

    if not sim_rows:
        print("simulate 결과 없음.")
        return

    try:
        print("SIM rows", len(sim_rows))
        append_sim_results_to_sheet(sim_rows)
    except Exception as e:
        print("SIM_sheet_error", repr(e))

    print("simulate_end")


def log_today_trades_to_sheet():
    print("log_today_trades_to_sheet")
    client = KiwoomClient()
    if not client.login():
        print("로그인 실패")
        return

    accounts = client.get_accounts()
    if not accounts:
        print("계좌 없음.")
        return

    account_no = accounts[0]
    print("account", account_no)

    journal = client.get_today_trade_journal(account_no)
    summary = journal.get("summary", {})
    details = journal.get("details", [])
    print("trade_count", len(details))

    append_trades_to_sheet(account_no=account_no, summary=summary, trades=details)

    print("try_stats")
    try:
        calculate_and_write_trade_stats()
    except Exception as e:
        print("stats_error", repr(e))


def update_recommend_sheet_results(limit: int = 3):
    print("eval")
    rows = get_recommend_rows(limit=limit)
    if not rows:
        print("eval rows 없음.")
        return

    print("eval rows", len(rows))
    client = KiwoomClient()
    if not client.login():
        print("eval 로그인 실패")
        return

    updated_rows: List[List[str]] = []

    for row in rows:
        try:
            rec_date_str = row[0]
            code = row[1]
        except IndexError:
            print("eval row malformed", row)
            continue

        try:
            rec_date = datetime.strptime(rec_date_str, "%Y-%m-%d").date()
        except ValueError:
            print("eval date parse error", rec_date_str)
            continue

        print("eval", "code", code, "date", rec_date)

        candles = client.get_daily_candles(code, 60)
        if not candles:
            print("eval no candles", code)
            continue

        close_by_date: Dict[datetime.date, float] = {}
        for c in candles:
            dstr = c.get("date")
            close = c.get("close")
            if not dstr or close is None:
                continue
            try:
                d = datetime.strptime(dstr, "%Y%m%d").date()
            except ValueError:
                continue
            close_by_date[d] = float(close)

        d0 = rec_date
        d5 = rec_date + timedelta(days=5)
        d10 = rec_date + timedelta(days=10)

        base = close_by_date.get(d0)
        c5 = close_by_date.get(d5)
        c10 = close_by_date.get(d10)

        def calc_ret(b, x):
            if b is None or x is None or b <= 0:
                return ""
            return round(x / b - 1.0, 2) * 100.0

        d5_ret = calc_ret(base, c5)
        d10_ret = calc_ret(base, c10)

        while len(row) < 15:
            row.append("")
        row[13] = d5_ret
        row[14] = d10_ret

        updated_rows.append(row)

    if not updated_rows:
        print("eval updated_rows 없음.")
        return

    update_recommend_rows(updated_rows)
    print("eval_end")


def main():
    import sys

    mode = "scan"
    extra_code: Optional[str] = None

    if len(sys.argv) >= 2:
        mode = sys.argv[1].strip()
    if len(sys.argv) >= 3:
        extra_code = sys.argv[2].strip()

    try:
        if mode == "trades":
            log_today_trades_to_sheet()
        elif mode == "eval":
            update_recommend_sheet_results()
        elif mode == "simulate":
            run_simulation()
        else:
            run_scanner_extra(extra_code)
    except Exception as e:
        print("main_error", repr(e))


if __name__ == "__main__":
    main()
