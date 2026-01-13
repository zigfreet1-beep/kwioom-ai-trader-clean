from typing import List, Dict, Optional

from datetime import datetime, timedelta

import json
import time
import os      # ← 추가
import requests

from kiwoom_client import KiwoomClient

# 실제 sheet_client.py 함수 이름에 맞게 조정 필요
from sheet_client import (
    append_candidates_to_sheet,
    append_trades_to_sheet,
    get_recommend_rows,
    update_recommend_rows,
    append_sim_results_to_sheet,
    calculate_and_write_trade_stats,
    update_candidates_with_n8n_results,
    update_scores_to_AK_AM,
    sort_specific_rows_by_AM_desc,
)

TITLE = "kiwoom_sim"

# ================================
# Telegram 알림 유틸
# ================================

TELEGRAM_BOT_TOKEN = "8237488681:AAFyUPpy4ArFeIGq0ZaE7wTB6Xh27wUgHLY"
TELEGRAM_CHAT_ID = "5011778593"


def send_telegram_message(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("TELEGRAM CONFIG MISSING")
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        data = {"chat_id": TELEGRAM_CHAT_ID, "text": text}
        r = requests.post(url, data=data, timeout=3)
        print("TELEGRAM_STATUS", r.status_code)
    except Exception as e:
        print("TELEGRAM_ERROR", repr(e))


def notify_trade(trade: Dict) -> None:
    side = trade.get("side", "")
    code = trade.get("code", "")
    name = trade.get("name", "")
    price = trade.get("price", 0)
    qty = trade.get("qty", 0)
    reason = trade.get("reason", "")
    pnl_pct = trade.get("pnl_pct", None)

    lines = [
        f"[{side}] {code} {name}",
        f"가격: {price:,} / 수량: {qty}",
        f"사유: {reason}",
    ]
    if pnl_pct is not None:
        lines.append(f"수익률: {pnl_pct:.2f}%")
    send_telegram_message("\n".join(lines))


TITLE = "kiwoom_sim"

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

# ================================
# n8n / 점수 계산 유틸 (kiwoom_main에서 이식)
# ================================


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
        if per < 8:
            score -= 1
        elif 8 <= per <= 20:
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


def score_and_pick_top_k_for_sim(
    candidates: List[Dict],
    n8n_results: List[Dict],
    top_k: int = 30,
) -> List[Dict]:
    """
    kiwoom_main.score_and_pick_top_k의 축소버전.
    - 후보(candidates)에 n8n 결과를 merge
    - tech/fund/n8n score 합으로 내림차순 정렬
    - 상위 top_k 리턴
    """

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


def send_to_n8n_and_get_results_for_sim(candidates: List[Dict]) -> List[Dict]:
    """
    kiwoom_main.send_to_n8n_and_update_sheet의 단순화 버전.
    - kiwoom_auto_trader.send_to_n8n 호출
    - JSON 파싱해서 results 리스트만 리턴
    - 시트 업데이트는 하지 않음 (sim 용)
    """

    from kiwoom_auto_trader import send_to_n8n  # 순환 import 방지용 내부 import

    for c in candidates:
        code = c.get("code")
        if not code:
            continue
        _ = str(code).zfill(6)

    try:
        resp_text = send_to_n8n(candidates, top5=None)
    except Exception as e:
        print("n8n_send_error_sim", repr(e))
        return []

    if not resp_text:
        print("n8n_empty_response_sim")
        return []

    try:
        n8n_results = json.loads(resp_text)
        if isinstance(n8n_results, dict):
            n8n_results = n8n_results.get("results", [])
    except Exception as e:
        print("n8n_json_error_sim", repr(e))
        return []

    if not n8n_results:
        print("n8n_no_results_sim")
        return []

    print("n8n_results_count_sim", len(n8n_results))
    return n8n_results


# ================================
# GLOBAL CONFIG FOR AUTO MODE
# ================================

RECOMMEND_SCORE_CUT_TODAY = 60
RECOMMEND_SCORE_CUT_NEXTDAY = 50
MAX_CANDIDATES_TODAY = 30
MAX_WATCHLIST_NEXTDAY = 40
MIN_LIQUIDITY_LEVELS = {"GOOD", "NORMAL"}
MAX_TRADE_VALUE_RANK_PCT = 80.0
RISK_PER_TRADE = 0.01
MAX_OPEN_POSITIONS = 3

# ================================
# 1차 필터: 상위 80개 -> 30개 (SIM용)
# ================================


def filter_candidates_basic_live(cands: List[Dict]) -> List[Dict]:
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

        if is_product_like_fund_or_etf(name):
            continue

        if code in large_cap_codes:
            continue

        c["code"] = code.zfill(6)
        filtered.append(c)

    filtered.sort(key=lambda x: x.get("trade_value", 0), reverse=True)
    return filtered


def filter_candidates_basic_sim(cands: List[Dict]) -> List[Dict]:
    base = filter_candidates_basic_live(cands)
    if not base:
        return []

    filtered: List[Dict] = []

    for c in base:
        code = str(c.get("code", ""))
        price = c.get("price", 0)
        market = c.get("market", "")

        if market == "KOSPI" and price >= 80000:
            continue

        if not (10000 <= price <= 300000):
            continue

        filtered.append(c)

    filtered.sort(key=lambda x: x.get("trade_value", 0), reverse=True)
    return filtered


def get_filtered_top_n_for_sim(
    client: KiwoomClient,
    target_n: int = 30,
    pool_size: int = 80,
) -> List[Dict]:
    """
    1단계: 거래대금 top pool_size -> 1차 필터 -> 상위 target_n
    2단계(n8n): 이 리스트를 n8n에 보내고, tech/fund/n8n 점수로 다시 상위 target_n 재정렬
    """

    raw_list = client.get_top_by_trade_value("000", "0", pool_size)
    print("SCAN_POOLSIZE_SIM", pool_size, len(raw_list))

    filtered = filter_candidates_basic_sim(raw_list)
    first_cut = filtered[:target_n] if len(filtered) > target_n else filtered

    # n8n 검증 및 점수 반영
    n8n_results = send_to_n8n_and_get_results_for_sim(first_cut)
    if not n8n_results:
        print("WARN: n8n 결과 없음 -> 1차 필터 결과 그대로 사용")
        return first_cut

    second_cut = score_and_pick_top_k_for_sim(first_cut, n8n_results, top_k=target_n)
    print("SIM_N8N_TOPSIZE", len(second_cut))
    return second_cut


# ================================
# 블록0: 전략 메타 초기화
# ================================


def init_strategy_meta(c: Dict) -> None:
    c.setdefault("strategy_type", "TREND")
    c.setdefault("entry_mode", "CONFIRMATION")
    c.setdefault("daily_trend_state", "UNKNOWN")
    c.setdefault("daily_price_zone", "UNKNOWN")
    c.setdefault("daily_entry_zone", c.get("daily_price_zone", "UNKNOWN"))
    c.setdefault("session_mode", "FULLDAY")
    c.setdefault("position_size_group", "MEDIUM")
    c.setdefault("scenario_tag", "S1_S5")
    c.setdefault("risk_reward_type", "TREND45P")
    c.setdefault("stop_type", "PCT_LEVEL")
    c.setdefault("multitf_alignment", "D_UNKNOWN_30M_UNKNOWN_3M_UNKNOWN")
    c.setdefault("is_bull_consolidation", False)
    c.setdefault("allowed_long_mode", "UNKNOWN")
    c.setdefault("trade_candidate", False)
    c.setdefault("upper_tf_pullback_ok", False)
    c.setdefault("entry_pattern_ok_3m", False)
    c.setdefault("entry_timing_ok_sim", False)
    c.setdefault("entry_label_3m", "NONE")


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


# ================================
# SCALP 관련 계산 (연구/로그용)
# ================================


def is_scalp_feasible(
    open_price: float,
    high_price: float,
    low_price: float,
    current_price: float,
    target_return: float = 0.003,
    high_buffer: float = 0.02,
) -> bool:
    if current_price <= 0 or high_price <= 0:
        return False
    try:
        if open_price > 0:
            ratio = current_price / open_price
            if ratio > 5.0 or ratio < 0.2:
                print(
                    "SCALP_SCALE_MISMATCH_DEBUG",
                    f"O={open_price} H={high_price} C={current_price}",
                    f"ratio={ratio:.2f} -> force_pass",
                )
                return True
    except Exception:
        pass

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


def calc_ma_values(values: List[int], window: int) -> float:
    vals = [v for v in values if v > 0]
    return sum(vals[-window:]) / window if len(vals) >= window else 0.0


# ================================
# 일봉 박스/레벨/추세/수렴
# ================================


def classify_daily_trend_state(closes: List[int], ma5: float, ma20: float) -> str:
    vals = [c for c in closes if c > 0]
    if len(vals) < 20 or ma5 <= 0 or ma20 <= 0:
        return "UNKNOWN"
    if len(vals) < 3:
        return "UNKNOWN"

    span = min(10, len(vals))
    recent_for_ma5 = vals[-span:]
    mid = len(recent_for_ma5) // 2
    first_half = recent_for_ma5[:mid]
    second_half = recent_for_ma5[mid:]

    if not first_half or not second_half:
        ma5_slope_recent = 0.0
    else:
        ma5_slope_recent = (sum(second_half) / len(second_half)) - (
            sum(first_half) / len(first_half)
        )

    above_5_cnt = 0
    below_5_cnt = 0

    tmp_vals = vals[-8:]
    if len(tmp_vals) >= 5:
        for i in range(-3, 0):
            win = tmp_vals[: i + 5] if i + 5 > 0 else tmp_vals
            ma5_local = sum(win[-5:]) / 5 if len(win) >= 5 else 0.0
            close_i = vals[i]
            if ma5_local > 0:
                if close_i >= ma5_local:
                    above_5_cnt += 1
                if close_i <= ma5_local:
                    below_5_cnt += 1

    recent10 = vals[-10:] if len(vals) >= 10 else vals
    if recent10:
        mid_price = sum(recent10) / len(recent10)
        hi10 = max(recent10)
        lo10 = min(recent10)
        if mid_price > 0:
            hi_dev = (hi10 / mid_price - 1.0) * 100.0
            lo_dev = (lo10 / mid_price - 1.0) * 100.0
        else:
            hi_dev, lo_dev = 0.0, 0.0
    else:
        hi_dev, lo_dev = 0.0, 0.0

    if ma5 > ma20 and ma5_slope_recent > 0 and above_5_cnt >= 3:
        return "UPTREND"

    if ma5 < ma20 and ma5_slope_recent < 0 and below_5_cnt >= 3:
        return "DOWNTREND"

    if (
        abs(hi_dev) <= 3.0
        and abs(lo_dev) <= 3.0
        and abs(ma5_slope_recent) <= (ma5 * 0.001 if ma5 > 0 else 0.0)
    ):
        return "BOX_RANGE"

    return "UNKNOWN"


def compute_daily_box_levels(closes: List[int]) -> Dict[str, float]:
    vals = [c for c in closes if c > 0]
    if len(vals) < 3:
        return {"box_low_D": 0.0, "box_high_D": 0.0, "mid_D": 0.0, "range_D": 0.0}

    recentN = vals[-5:] if len(vals) >= 5 else vals[-3:]
    box_low_D = float(min(recentN))
    box_high_D = float(max(recentN))
    mid_D = (box_low_D + box_high_D) / 2.0
    range_D = box_high_D - box_low_D

    if range_D <= 0:
        return {
            "box_low_D": box_low_D,
            "box_high_D": box_high_D,
            "mid_D": mid_D,
            "range_D": 0.0,
        }

    return {
        "box_low_D": box_low_D,
        "box_high_D": box_high_D,
        "mid_D": mid_D,
        "range_D": range_D,
    }


def classify_daily_price_zone(current_price: float, box_info: Dict[str, float]) -> str:
    box_low_D = box_info.get("box_low_D", 0.0)
    box_high_D = box_info.get("box_high_D", 0.0)
    mid_D = box_info.get("mid_D", 0.0)
    range_D = box_info.get("range_D", 0.0)

    if (
        current_price <= 0
        or box_low_D <= 0
        or box_high_D <= box_low_D
        or range_D <= 0
    ):
        return "UNKNOWN"

    p = current_price
    nl1 = box_low_D + 0.15 * range_D
    nl2 = box_low_D + 0.30 * range_D
    nl3 = box_low_D + 0.45 * range_D
    nh1 = box_low_D + 0.55 * range_D
    nh2 = box_low_D + 0.70 * range_D
    nh3 = box_low_D + 0.85 * range_D
    mid_low = mid_D - 0.05 * range_D
    mid_high = mid_D + 0.05 * range_D

    if box_low_D <= p < nl1:
        return "near_low1"
    if nl1 <= p < nl2:
        return "near_low2"
    if nl2 <= p < nl3:
        return "near_low3"
    if mid_low <= p <= mid_high:
        return "mid"
    if nh1 <= p < nh2:
        return "near_high1"
    if nh2 <= p < nh3:
        return "near_high2"
    if nh3 <= p <= box_high_D:
        return "near_high3"
    if abs(p - box_high_D) / box_high_D <= 0.002:
        return "box_top"
    if p < box_low_D:
        return "below_box"
    if p > box_high_D:
        return "above_box"
    return "UNKNOWN"


def detect_uptrend_convergence(
    closes: List[int],
    ma5: float,
    ma20: float,
    daily_trend_state: str,
) -> bool:
    if daily_trend_state != "UPTREND":
        return False

    vals = [c for c in closes if c > 0]
    if len(vals) < 25 or ma5 <= 0 or ma20 <= 0:
        return False

    recent = vals[-25:]
    gaps: List[float] = []

    for i in range(10, len(recent)):
        win = recent[: i + 1]
        if len(win) < 20:
            continue
        ma5_local = sum(win[-5:]) / 5
        ma20_local = sum(win[-20:]) / 20
        gaps.append(abs(ma5_local - ma20_local))

    if len(gaps) < 3:
        return False

    last3 = gaps[-3:]
    first3 = gaps[:3]

    if not first3 or not last3:
        return False

    avg_first = sum(first3) / len(first3)
    avg_last = sum(last3) / len(last3)

    return avg_last < avg_first


def detect_ma5_turn_up(closes: List[int]) -> bool:
    vals = [c for c in closes if c > 0]
    if len(vals) < 10:
        return False

    recent = vals[-14:] if len(vals) >= 14 else vals[-10:]
    if len(recent) < 7:
        return False

    ma5_seq: List[float] = []
    for i in range(len(recent)):
        win = recent[: i + 1]
        if len(win) < 5:
            continue
        ma5_seq.append(sum(win[-5:]) / 5)

    if len(ma5_seq) < 4:
        return False

    n = len(ma5_seq)
    mid = n // 2
    first = ma5_seq[:mid]
    second = ma5_seq[mid:]

    if len(first) < 2 or len(second) < 2:
        return False

    def _avg_slope(seq: List[float]) -> float:
        xs = list(range(len(seq)))
        sum_x = sum(xs)
        sum_y = sum(seq)
        sum_xx = sum(x * x for x in xs)
        sum_xy = sum(x * y for x, y in zip(xs, seq))
        denom = len(seq) * sum_xx - sum_x * sum_x
        if denom == 0:
            return 0.0
        return (len(seq) * sum_xy - sum_x * sum_y) / denom

    slope_first = _avg_slope(first)
    slope_second = _avg_slope(second)

    return (slope_first < 0.0) and (slope_second > 0.0)


def assign_risk_budget_tag(
    strategy_type: str,
    daily_trend_state: str,
    daily_price_zone: str,
) -> str:
    stype = strategy_type or "TREND"
    tag = "HALF"

    if (
        daily_trend_state == "UPTREND"
        and daily_price_zone in ("near_low1", "near_low2", "near_low3", "mid")
        and stype in ("TREND", "MADI")
    ):
        tag = "FULL"

    if stype == "SCALP":
        tag = "SCALP_ONLY"

    if daily_price_zone in ("near_high1", "near_high2", "near_high3", "box_top", "above_box"):
        if stype in ("TREND", "MADI"):
            tag = "HALF"

    return tag


# ================================
# 중장기 박스 (20~40일, 회귀선 포함)
# ================================


def _linear_regression_slope(y: List[float]) -> float:
    n = len(y)
    if n < 2:
        return 0.0
    xs = list(range(n))
    sum_x = sum(xs)
    sum_y = sum(y)
    sum_xx = sum(x * x for x in xs)
    sum_xy = sum(x * v for x, v in zip(xs, y))
    denom = n * sum_xx - sum_x * sum_x
    if denom == 0:
        return 0.0
    return (n * sum_xy - sum_x * sum_y) / denom


def detect_mid_term_boxes(closes: List[int]) -> Dict[str, float]:
    result = {
        "mid_term_box_low_1": 0.0,
        "mid_term_box_high_1": 0.0,
        "mid_term_box_mid_1": 0.0,
        "mid_term_box_low_2": 0.0,
        "mid_term_box_high_2": 0.0,
        "mid_term_box_mid_2": 0.0,
    }

    vals = [c for c in closes if c > 0]
    if len(vals) < 25:
        return result

    def _compute_box(seg: List[int]) -> Dict[str, float]:
        seg_vals = [float(x) for x in seg if x > 0]
        if len(seg_vals) < 15:
            return {"low": 0.0, "high": 0.0, "mid": 0.0}
        seg_sorted = sorted(seg_vals)
        n = len(seg_sorted)
        mid = seg_sorted[n // 2]
        if mid <= 0:
            return {"low": 0.0, "high": 0.0, "mid": 0.0}
        lo, hi = min(seg_vals), max(seg_vals)
        if (hi / mid - 1.0) * 100.0 > 15.0 or (lo / mid - 1.0) * 100.0 < -15.0:
            return {"low": 0.0, "high": 0.0, "mid": 0.0}
        lower = mid * 0.95
        upper = mid * 1.05
        inside = [x for x in seg_vals if lower <= x <= upper]
        if len(inside) / len(seg_vals) < 0.7:
            return {"low": 0.0, "high": 0.0, "mid": 0.0}
        slope = _linear_regression_slope(seg_vals)
        if abs(slope) > mid * 0.0015:
            return {"low": 0.0, "high": 0.0, "mid": 0.0}
        return {"low": float(lo), "high": float(hi), "mid": float(mid)}

    recent40 = vals[-40:] if len(vals) >= 40 else vals
    if len(recent40) >= 20:
        seg1 = recent40[-20:]
        box1 = _compute_box(seg1)
        result["mid_term_box_low_1"] = box1["low"]
        result["mid_term_box_high_1"] = box1["high"]
        result["mid_term_box_mid_1"] = box1["mid"]

    if len(recent40) >= 30:
        seg2 = recent40[:-10]
        seg2 = seg2[-20:] if len(seg2) >= 20 else seg2
        box2 = _compute_box(seg2)
        result["mid_term_box_low_2"] = box2["low"]
        result["mid_term_box_high_2"] = box2["high"]
        result["mid_term_box_mid_2"] = box2["mid"]

    return result


def classify_mid_term_box_position(
    current_price: float,
    mid_box_low: float,
    mid_box_high: float,
    mid_box_mid: float,
) -> str:
    if (
        current_price <= 0
        or mid_box_low <= 0
        or mid_box_high <= mid_box_low
        or mid_box_mid <= 0
    ):
        return "UNKNOWN"

    p = current_price
    if mid_box_low <= p <= mid_box_mid:
        return "LOW_TO_MID"
    if mid_box_mid < p <= mid_box_high:
        return "MID_TO_HIGH"
    return "OUT_OF_BOX"


# ================================
# 30분 / 3분 intraday features
# ================================


def get_intraday_features_30m(client: KiwoomClient, code: str) -> Dict[str, object]:
    try:
        candles = client.get_30m_candles(code, count=60)
    except Exception:
        return {"intraday_trend_state_30m": "UNKNOWN", "intraday_30m_ok_for_long": True}

    if not candles:
        return {"intraday_trend_state_30m": "UNKNOWN", "intraday_30m_ok_for_long": True}

    closes = [c.get("close", 0) for c in candles]
    ma_short = calc_ma_values(closes, 3)
    ma_long = calc_ma_values(closes, 10)

    state = "UNKNOWN"
    if ma_short > 0 and ma_long > 0:
        if ma_short > ma_long:
            state = "UP"
        elif ma_short < ma_long:
            state = "DOWN"
        else:
            state = "NEUTRAL"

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
    """
    3분봉 intraday 특징 계산 및 패턴 전처리.[file:3]
    """
    try:
        candles = client.get_3m_candles(code, count=30)
    except Exception:
        return {
            "intraday_pullback_3m": "UNKNOWN",
            "intraday_3m_ok_for_entry": True,
            "volume_decreasing_3m": False,
            "ma_converging_3m": False,
            "has_tail_support_3m": False,
        }

    if not candles:
        return {
            "intraday_pullback_3m": "UNKNOWN",
            "intraday_3m_ok_for_entry": True,
            "volume_decreasing_3m": False,
            "ma_converging_3m": False,
            "has_tail_support_3m": False,
        }

    recent = candles[-5:] if len(candles) >= 5 else candles

    highs = [c.get("high", 0) for c in recent]
    closes = [c.get("close", 0) for c in recent]
    opens = [c.get("open", 0) for c in recent]
    lows = [c.get("low", 0) for c in recent]
    vols = [c.get("volume", 0) for c in recent]

    # 1) pullback 상태
    if not highs or not closes:
        intraday_pullback_3m = "UNKNOWN"
        intraday_3m_ok_for_entry = True
    else:
        recent_high, current = max(highs), closes[-1]
        if recent_high <= 0 or current <= 0:
            intraday_pullback_3m = "UNKNOWN"
            intraday_3m_ok_for_entry = True
        else:
            ddpct = (current / recent_high - 1.0) * 100.0
            if -5.0 <= ddpct <= -1.0:
                intraday_pullback_3m, intraday_3m_ok_for_entry = "PULLBACK_OK", True
            elif ddpct >= 0.0:
                intraday_pullback_3m, intraday_3m_ok_for_entry = "OVERHEATED", False
            else:
                intraday_pullback_3m, intraday_3m_ok_for_entry = "NONE", False

            print(
                "MTF_3M",
                f"code={code}",
                f"recenthigh={recent_high}",
                f"current={current}",
                f"ddpct={ddpct:.2f}",
                f"state={intraday_pullback_3m}",
                f"ok_entry={intraday_3m_ok_for_entry}",
            )

    # 2) volume_decreasing_3m
    if len(vols) >= 5:
        vol_front = vols[:3]
        vol_back = vols[-3:]
        avg_front = sum(vol_front) / len(vol_front) if vol_front else 0
        avg_back = sum(vol_back) / len(vol_back) if vol_back else 0
        volume_decreasing_3m = avg_back <= avg_front * 0.7 if avg_front > 0 else False
    else:
        volume_decreasing_3m = False

    # 3) ma_converging_3m
    if len(closes) >= 6:
        gaps = []
        for i in range(len(closes)):
            win = closes[: i + 1]
            if len(win) < 10:
                continue
            ma3 = sum(win[-3:]) / 3
            ma10 = sum(win[-10:]) / 10
            gaps.append(abs(ma3 - ma10))
        if len(gaps) >= 6:
            gap_front = gaps[:3]
            gap_back = gaps[-3:]
            avg_front_gap = sum(gap_front) / len(gap_front)
            avg_back_gap = sum(gap_back) / len(gap_back)
            ma_converging_3m = avg_back_gap <= avg_front_gap * 0.7 if avg_front_gap > 0 else False
        else:
            ma_converging_3m = False
    else:
        ma_converging_3m = False

    # 4) has_tail_support_3m
    has_tail_support_3m = False
    for o, c, l, h in zip(opens[-5:], closes[-5:], lows[-5:], highs[-5:]):
        body = abs(c - o)
        lower_shadow = min(o, c) - l
        if body > 0 and lower_shadow >= body * 2:
            if c >= o or c >= l * 1.02:
                has_tail_support_3m = True
                break

    print(
        "PATTERN_3M_RAW",
        f"code={code}",
        f"pullback={intraday_pullback_3m}",
        f"vol_dec={volume_decreasing_3m}",
        f"ma_conv={ma_converging_3m}",
        f"tail_sup={has_tail_support_3m}",
    )

    return {
        "intraday_pullback_3m": intraday_pullback_3m,
        "intraday_3m_ok_for_entry": intraday_3m_ok_for_entry,
        "volume_decreasing_3m": volume_decreasing_3m,
        "ma_converging_3m": ma_converging_3m,
        "has_tail_support_3m": has_tail_support_3m,
    }


# ================================
# 3분봉 패턴 점수 / 확인 매수
# ================================


def calc_entry_pattern_score_3m(
    intraday_pullback_3m: str,
    volume_decreasing_3m: bool,
    ma_converging_3m: bool,
    has_tail_support_3m: bool,
) -> int:
    """
    완화 버전: 꼬리 지지는 필수, 나머지는 가점.[file:3]
    """
    if not has_tail_support_3m:
        return 0

    score = 0

    if intraday_pullback_3m == "PULLBACK_OK":
        score += 2
    if volume_decreasing_3m:
        score += 1
    if ma_converging_3m:
        score += 1

    return score


def is_entry_pattern_ok_3m_relaxed(score: int, threshold: int = 1) -> bool:
    return score >= threshold


# ================================
# AF/VL 계열 패턴 (확인 매매용)
# ================================


def classify_entry_label(
    is_breakout_predict: bool,
    is_pullback_predict: bool,
    is_breakout_confirm: bool,
    is_pullback_confirm: bool,
) -> str:
    """
    확인 vs 예측 매매 라벨.[file:3]
    """
    if is_breakout_confirm and not (is_breakout_predict or is_pullback_predict):
        return "CONFIRM_BREAKOUT"
    if is_pullback_confirm and not (is_breakout_predict or is_pullback_predict):
        return "CONFIRM_PULLBACK"

    if is_pullback_predict and is_breakout_confirm:
        return "CONFIRM_PULLBACK_TO_BREAKOUT"
    if is_breakout_predict and is_pullback_confirm:
        return "CONFIRM_BREAKOUT_TO_PULLBACK"

    if is_breakout_predict or is_pullback_predict:
        return "PREDICT"

    return "NONE"


def detect_af_like_long_pattern(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    vols: List[float],
) -> Dict[str, bool]:
    """
    AF 계열 롱 확인 패턴 단순화.[file:3]
    """
    n = len(closes)
    if n < 20:
        return {
            "has_A": False,
            "has_F": False,
            "has_AF_breakout_confirm": False,
            "is_VF": False,
            "is_ALF": False,
            "is_AFF": False,
        }

    ranges = [h - l for h, l in zip(highs, lows)]
    avg_range = sum(ranges[:-5]) / max(len(ranges) - 5, 1)
    avg_vol = sum(vols[:-5]) / max(len(vols) - 5, 1)

    has_A = False
    a_idx = None
    for i in range(n - 6, n - 3):
        if i <= 0 or i >= n:
            continue
        if ranges[i] >= avg_range * 1.8 and vols[i] >= avg_vol * 1.8:
            if closes[i] > closes[i - 1]:
                has_A = True
                a_idx = i
                break

    if not has_A:
        return {
            "has_A": False,
            "has_F": False,
            "has_AF_breakout_confirm": False,
            "is_VF": False,
            "is_ALF": False,
            "is_AFF": False,
        }

    a_high = highs[a_idx]
    a_mid = (highs[a_idx] + lows[a_idx]) / 2
    f_start = a_idx + 1
    f_end = min(n - 3, a_idx + 10)

    has_F = False
    f_low, f_high = a_high, 0.0
    f_len = 0
    vol_front = vols[a_idx]
    vol_f = []

    for i in range(f_start, f_end):
        if closes[i] >= a_mid and lows[i] >= a_mid * 0.95:
            f_len += 1
            f_low = min(f_low, lows[i])
            f_high = max(f_high, highs[i])
            vol_f.append(vols[i])

    if f_len >= 3:
        if vol_f and vol_front > 0 and (sum(vol_f) / len(vol_f)) <= vol_front * 0.7:
            has_F = True

    has_AF_breakout_confirm = False
    if has_F:
        ref_level = max(a_high, f_high)
        for i in range(f_end, n):
            if highs[i] > ref_level and vols[i] >= avg_vol * 1.5 and closes[i] > ref_level:
                has_AF_breakout_confirm = True
                break

    is_VF = has_AF_breakout_confirm and not has_A
    is_ALF = has_A and has_F and f_len >= 5
    is_AFF = has_A and has_F and f_len >= 8

    return {
        "has_A": has_A,
        "has_F": has_F,
        "has_AF_breakout_confirm": has_AF_breakout_confirm,
        "is_VF": is_VF,
        "is_ALF": is_ALF,
        "is_AFF": is_AFF,
    }


def detect_vl_short_pattern(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    vols: List[float],
) -> Dict[str, bool]:
    """
    VL 계열 숏 확인 패턴 단순화.[file:3]
    """
    n = len(closes)
    if n < 20:
        return {
            "has_V": False,
            "has_L": False,
            "has_VL_breakdown_confirm": False,
        }

    ranges = [h - l for h, l in zip(highs, lows)]
    avg_range = sum(ranges[:-5]) / max(len(ranges) - 5, 1)
    avg_vol = sum(vols[:-5]) / max(len(vols) - 5, 1)

    has_V = False
    v_idx = None
    for i in range(n - 6, n - 3):
        if i <= 0 or i >= n:
            continue
        if ranges[i] >= avg_range * 1.8 and vols[i] >= avg_vol * 1.8:
            if closes[i] < closes[i - 1]:
                has_V = True
                v_idx = i
                break

    if not has_V:
        return {
            "has_V": False,
            "has_L": False,
            "has_VL_breakdown_confirm": False,
        }

    v_mid = (highs[v_idx] + lows[v_idx]) / 2
    l_start = v_idx + 1
    l_end = min(n - 3, v_idx + 10)

    has_L = False
    l_low = highs[v_idx]
    vol_front = vols[v_idx]
    vol_l = []
    l_len = 0

    for i in range(l_start, l_end):
        if closes[i] <= v_mid and highs[i] <= v_mid * 1.05:
            l_len += 1
            l_low = min(l_low, lows[i])
            vol_l.append(vols[i])

    if l_len >= 3:
        if vol_l and vol_front > 0 and (sum(vol_l) / len(vol_l)) <= vol_front * 0.7:
            has_L = True

    has_VL_breakdown_confirm = False
    if has_L:
        ref_level = l_low
        for i in range(l_end, n):
            if lows[i] < ref_level * 0.995 and vols[i] >= avg_vol * 1.5 and closes[i] < ref_level:
                has_VL_breakdown_confirm = True
                break

    return {
        "has_V": has_V,
        "has_L": has_L,
        "has_VL_breakdown_confirm": has_VL_breakdown_confirm,
    }


# ================================
# 손절/익절 계산 + 시나리오
# ================================


def calc_stop_and_target(
    price: float,
    ma20: float,
    closes: List[int],
    strategy_type: str,
    price_group: str,
) -> Dict[str, int]:
    valid_closes = [c for c in closes if c > 0]
    if not valid_closes or price <= 0:
        return {"stop_loss": 0, "target_price": 0, "target_price_2": 0}

    recent = valid_closes[-20:] if len(valid_closes) >= 20 else valid_closes
    recent_low, prev_high = min(recent), max(recent)

    base_support = (
        max(recent_low, ma20)
        if (ma20 > 0 and price >= ma20)
        else (recent_low if recent_low > 0 else (ma20 if ma20 > 0 else price))
    )

    stype = strategy_type if strategy_type in CONFIG else DEFAULTSTRATEGYTYPE
    pgroup = price_group if price_group in ("LOW", "HIGH") else classify_price_group(price)

    cfg = CONFIG.get(stype, CONFIG[DEFAULTSTRATEGYTYPE]).get(
        pgroup, CONFIG[DEFAULTSTRATEGYTYPE]["LOW"]
    )

    sl, tp = cfg.get("slpct", 4.0) / 100.0, cfg.get("tppct", 4.0) / 100.0

    stop_loss = max(base_support * 0.99, price * (1.0 - sl))

    t1 = max(prev_high, price * (1.0 + tp))
    t2 = min(price + (price - recent_low), price * 1.35)
    target_price = min(t2, max(t1, price * (1.0 + tp)))

    # 2차 익절: 1차보다 약간 위 (예: 전체 타겟)
    target_price_2 = int(round(target_price))

    print(
        "STOP_TARGET",
        f"stype={stype} pgroup={pgroup}",
        f"price={price}",
        f"tp_pct={cfg.get('tppct')} sl_pct={cfg.get('slpct')}",
        f"stoploss_int={int(round(stop_loss))}",
        f"targetprice_int={int(round(target_price))}",
    )

    return {
        "stop_loss": int(round(stop_loss)),
        "target_price": int(round(target_price * 0.7)),  # 1차
        "target_price_2": target_price_2,                 # 2차
    }


def assign_scenario_tag_for_entry(c: Dict) -> str:
    """
    시나리오 태그: SCALP / TREND / BOX 등.[file:3]
    """
    stype = c.get("strategy_type", "TREND")
    daily_trend = c.get("daily_trend_state", "UNKNOWN")

    if stype == "SCALP":
        return "S1_SCALP"
    if daily_trend == "UPTREND" and c.get("is_bull_consolidation"):
        return "S2_TREND_PYRAMID"
    if daily_trend == "BOX_RANGE":
        return "S3_BOX_PLAY"
    return "S5_DEFAULT"


# ================================
# 추천 스코어 (기술적·MTF 기반)
# ================================


def calc_trend_score(daily_trend_state: str, is_converging: bool, trend_30m: str) -> int:
    score = 0

    if daily_trend_state == "UPTREND":
        score += 20
    elif daily_trend_state == "BOX_RANGE":
        score += 10

    if is_converging:
        score += 5

    if trend_30m == "UP":
        score += 5
    elif trend_30m == "NEUTRAL":
        score += 2

    return min(score, 30)


def calc_box_score(daily_price_zone: str, mid_term_box_position: str) -> int:
    score = 0

    if daily_price_zone == "near_low1":
        score += 25
    elif daily_price_zone == "near_low2":
        score += 20
    elif daily_price_zone == "near_low3":
        score += 15
    elif daily_price_zone == "mid":
        score += 10
    elif daily_price_zone == "near_high1":
        score += 5
    elif daily_price_zone == "near_high2":
        score += 2

    if mid_term_box_position in ("LOW_TO_MID", "NEAR_BOX_LOW"):
        score += 5

    return min(score, 30)


def calc_volume_score(trade_value_rank_pct: float, liquidity_flag: str) -> int:
    score = 0

    if trade_value_rank_pct <= 10:
        score += 15
    elif trade_value_rank_pct <= 30:
        score += 10
    elif trade_value_rank_pct <= 60:
        score += 5

    if liquidity_flag == "GOOD":
        score += 5
    elif liquidity_flag == "NORMAL":
        score += 2

    return min(score, 20)


def calc_pattern_score(
    has_AF_daily: bool,
    has_AF_30m: bool,
    has_AF_3m: bool,
    has_VF_3m: bool,
    has_good_pullback_3m: bool,
    has_breakout_3m: bool,
    has_VL_top: bool,
) -> int:
    score = 0

    if has_AF_daily:
        score += 5
    if has_AF_30m:
        score += 3
    if has_AF_3m:
        score += 10
    elif has_VF_3m:
        score += 7
    if has_good_pullback_3m:
        score += 3
    if has_breakout_3m:
        score += 5
    if has_VL_top:
        score -= 5

    if score < 0:
        score = 0

    return min(score, 20)


def calc_recommend_score_for_base(base: Dict) -> int:
    daily_trend_state = base.get("daily_trend_state", "UNKNOWN")
    is_converging = bool(base.get("daily_uptrend_convergence", False))
    trend_30m = base.get("intraday_trend_state_30m", "UNKNOWN")
    daily_price_zone = base.get("daily_price_zone", "UNKNOWN")
    mid_term_box_position = base.get("mid_term_box_position", "UNKNOWN")
    trade_value_rank_pct = base.get("trade_value_rank_pct", 50.0)
    liquidity_flag = base.get("liquidity_flag", "NORMAL")

    has_AF_daily = bool(base.get("has_AF_daily", False))
    has_AF_30m = bool(base.get("has_AF_30m", False))
    has_AF_3m = bool(base.get("has_AF_3m", False))
    has_VF_3m = bool(base.get("has_VF_3m", False))
    has_good_pullback_3m = bool(base.get("has_good_pullback_3m", False))
    has_breakout_3m = bool(base.get("has_breakout_3m", False))
    has_VL_top = bool(base.get("has_VL_top", False))

    trend_score = calc_trend_score(daily_trend_state, is_converging, trend_30m)
    box_score = calc_box_score(daily_price_zone, mid_term_box_position)
    volume_score = calc_volume_score(trade_value_rank_pct, liquidity_flag)
    pattern_score = calc_pattern_score(
        has_AF_daily,
        has_AF_30m,
        has_AF_3m,
        has_VF_3m,
        has_good_pullback_3m,
        has_breakout_3m,
        has_VL_top,
    )

    total = trend_score + box_score + volume_score + pattern_score
    if total < 0:
        total = 0

    return min(total, 100)


# ================================
# AUTO MODE HELPER FUNCTIONS
# ================================


def is_candidate_valid_for_today(c: Dict) -> bool:
    if c.get("recommend_score", 0) < RECOMMEND_SCORE_CUT_TODAY:
        return False

    if c.get("liquidity_flag") not in MIN_LIQUIDITY_LEVELS:
        return False

    if c.get("trade_value_rank_pct", 100.0) > MAX_TRADE_VALUE_RANK_PCT:
        return False

    if c.get("risk_budget_tag") == "NO_LONG":
        return False

    if c.get("allowed_long_mode") == "NO_LONG":
        return False

    daily_trend = c.get("daily_trend_state", "UNKNOWN")
    daily_zone = c.get("daily_price_zone", "UNKNOWN")
    mid_pos = c.get("mid_term_box_position", "UNKNOWN")

    if daily_trend == "DOWNTREND":
        return False

    if daily_zone in ("near_high3", "box_top", "above_box"):
        return False

    if mid_pos == "OUT_OF_BOX":
        return False

    return True


def has_full_entry_scenario(c: Dict) -> bool:
    if not c.get("entry_timing_ok_sim", False):
        return False

    daily_trend = c.get("daily_trend_state", "UNKNOWN")
    daily_zone = c.get("daily_price_zone", "UNKNOWN")

    if daily_trend not in ("UPTREND", "BOX_RANGE"):
        return False

    if daily_zone not in ("near_low1", "near_low2", "near_low3", "mid"):
        return False

    return True


def is_confirm_long_entry(c: Dict) -> bool:
    """
    상위 프레임 통과 + 3분봉 AF/VF/ALF 확인 매수 라벨.[file:3]
    """
    if not has_full_entry_scenario(c):
        return False

    label = str(c.get("entry_label_3m", ""))
    if not label.startswith("CONFIRM_"):
        return False

    return True


def compute_position_size(account_equity: float, c: Dict) -> int:
    price = float(c.get("price", 0) or 0)
    stop = float(c.get("stop_loss", 0) or 0)

    if price <= 0 or stop <= 0 or stop >= price:
        return 0

    risk_per_share = price - stop
    if risk_per_share <= 0:
        return 0

    max_risk_amount = account_equity * RISK_PER_TRADE
    qty = int(max_risk_amount // risk_per_share)
    return max(qty, 0)


def should_open_position_for_code(
    c: Dict,
    state: Dict[str, str],
    positions: Dict[str, Dict],
) -> bool:
    code = c.get("code")
    if not code:
        return False

    if code in positions:
        return False

    if state.get(code, "FLAT") != "FLAT":
        return False

    if len(positions) >= MAX_OPEN_POSITIONS:
        return False

    if not is_candidate_valid_for_today(c):
        return False

    # 상위·하위 프레임 + 확인 매수 라벨
    if not is_confirm_long_entry(c):
        return False

    return True


# ================================
# 허용 롱 전략 모드 계산
# ================================


def _calc_allowed_long_mode(daily_trend_state: str, daily_price_zone: str) -> str:
    if daily_trend_state == "UPTREND":
        return "TREND_MADI_SCALP"
    if daily_trend_state == "BOX_RANGE":
        return "MADI_SCALP_ONLY"
    if daily_trend_state == "DOWNTREND":
        return "NO_LONG"
    return "MADI_SCALP_ONLY"


# ================================
# build_candidate_for_code
# ================================


def build_candidate_for_code(client: KiwoomClient, base: Dict) -> Dict:
    code, name = base.get("code"), base.get("name")
    print("---", code, name)

    try:
        print("get_daily_candles", code)
        candles = client.get_daily_candles(code, 60)
        if not candles:
            return base

        closes = [d.get("close", 0) for d in candles]

        if closes:
            base["price"] = closes[-1]
        last = candles[-1]
        base.update(
            {
                "open": last.get("open", base.get("price")),
                "high": last.get("high", 0),
                "low": last.get("low", 0),
                "volume": last.get("volume", 0),
            }
        )

        base["ma20"] = calc_ma_values(closes, 20)
        ma5 = calc_ma_values(closes, 5)

        daily_trend_state = classify_daily_trend_state(closes, ma5, base["ma20"])
        box_info = compute_daily_box_levels(closes)

        current_price = base.get("price", 0) or (closes[-1] if closes else 0)
        daily_price_zone = classify_daily_price_zone(current_price, box_info)

        daily_uptrend_conv = detect_uptrend_convergence(
            closes, ma5, base["ma20"], daily_trend_state
        )
        ma5_turn_up = detect_ma5_turn_up(closes)

        base["daily_trend_state"] = daily_trend_state
        base["daily_box_low_D"] = round(box_info.get("box_low_D", 0.0), 2)
        base["daily_box_high_D"] = round(box_info.get("box_high_D", 0.0), 2)
        base["daily_mid_D"] = round(box_info.get("mid_D", 0.0), 2)
        base["daily_price_zone"] = daily_price_zone
        base["daily_uptrend_convergence"] = bool(daily_uptrend_conv)
        base["daily_ma5_turn_up"] = bool(ma5_turn_up)

        is_bull_consolidation = (
            daily_trend_state == "UPTREND"
            and (bool(daily_uptrend_conv) or bool(ma5_turn_up))
        )
        base["is_bull_consolidation"] = is_bull_consolidation

        mid_boxes = detect_mid_term_boxes(closes)
        base["mid_term_box_low_1"] = round(mid_boxes.get("mid_term_box_low_1", 0.0), 2)
        base["mid_term_box_high_1"] = round(mid_boxes.get("mid_term_box_high_1", 0.0), 2)
        base["mid_term_box_mid_1"] = round(mid_boxes.get("mid_term_box_mid_1", 0.0), 2)
        base["mid_term_box_low_2"] = round(mid_boxes.get("mid_term_box_low_2", 0.0), 2)
        base["mid_term_box_high_2"] = round(mid_boxes.get("mid_term_box_high_2", 0.0), 2)
        base["mid_term_box_mid_2"] = round(mid_boxes.get("mid_term_box_mid_2", 0.0), 2)

        mid_box_low = base["mid_term_box_low_1"]
        mid_box_high = base["mid_term_box_high_1"]
        mid_box_mid = base["mid_term_box_mid_1"]

        mid_pos = classify_mid_term_box_position(
            current_price, mid_box_low, mid_box_high, mid_box_mid
        )
        base["mid_term_box_position"] = mid_pos

        base["swing_long_ok_theoretical"] = (
            daily_trend_state == "UPTREND"
            and daily_price_zone in ("near_low1", "near_low2", "near_low3", "mid")
        )

        strategy_type = base.get("strategy_type", "TREND")
        price_group = classify_price_group(base.get("price", 0))
        base["price_group"] = price_group

        risk_tag = assign_risk_budget_tag(
            strategy_type=strategy_type,
            daily_trend_state=base.get("daily_trend_state", "UNKNOWN"),
            daily_price_zone=base.get("daily_price_zone", "UNKNOWN"),
        )
        base["risk_budget_tag"] = risk_tag

        allowed_long_mode = _calc_allowed_long_mode(
            daily_trend_state=base.get("daily_trend_state", "UNKNOWN"),
            daily_price_zone=base.get("daily_price_zone", "UNKNOWN"),
        )
        base["allowed_long_mode"] = allowed_long_mode

        st_tg = calc_stop_and_target(
            base["price"],
            base["ma20"],
            closes,
            strategy_type,
            price_group,
        )
        base["stop_loss"] = st_tg["stop_loss"]
        base["target_price"] = st_tg["target_price"]
        base["target_price_2"] = st_tg["target_price_2"]

        # Intraday 30m / 3m
        m30 = get_intraday_features_30m(client, code)
        m3 = get_intraday_features_3m(client, code)
        base.update(m30)
        base.update(m3)

        base["multitf_alignment"] = (
            f"D_{base.get('daily_trend_state')}"
            f"_30M_{base.get('intraday_trend_state_30m', 'UNKNOWN')}"
            f"_3M_{base.get('intraday_pullback_3m', 'UNKNOWN')}"
        )

        # 기본 패턴/볼륨 플래그
        base.setdefault("trade_value_rank_pct", 50.0)
        base.setdefault("liquidity_flag", "NORMAL")
        base.setdefault("has_AF_daily", False)
        base.setdefault("has_AF_30m", False)
        base.setdefault("has_AF_3m", False)
        base.setdefault("has_VF_3m", False)
        base.setdefault(
            "has_good_pullback_3m",
            base.get("intraday_pullback_3m") == "PULLBACK_OK",
        )
        base.setdefault("has_breakout_3m", False)
        base.setdefault("has_VL_top", False)

        # 전략 메타 초기화
        init_strategy_meta(base)

        # 3분봉 패턴 점수/완화판
        pullback_state = base.get("intraday_pullback_3m", "UNKNOWN")
        vol_dec = bool(base.get("volume_decreasing_3m", False))
        ma_conv = bool(base.get("ma_converging_3m", False))
        tail_support = bool(base.get("has_tail_support_3m", False))

        pattern_score_3m = calc_entry_pattern_score_3m(
            pullback_state,
            vol_dec,
            ma_conv,
            tail_support,
        )
        entry_pattern_ok_3m = is_entry_pattern_ok_3m_relaxed(pattern_score_3m)

        base["entry_pattern_ok_3m"] = entry_pattern_ok_3m
        base["entry_pattern_score_3m"] = pattern_score_3m

        # 3분봉 전체 캔들로 AF/VL 패턴 탐지
        try:
            m3_full = client.get_3m_candles(code, count=80)
        except Exception:
            m3_full = []

        if m3_full:
            h3 = [c.get("high", 0) for c in m3_full]
            l3 = [c.get("low", 0) for c in m3_full]
            c3 = [c.get("close", 0) for c in m3_full]
            v3 = [c.get("volume", 0) for c in m3_full]

            af_flags = detect_af_like_long_pattern(h3, l3, c3, v3)
            vl_flags = detect_vl_short_pattern(h3, l3, c3, v3)

            base["has_AF_3m"] = bool(af_flags["has_AF_breakout_confirm"])
            base["has_VF_3m"] = bool(af_flags["is_VF"])
            base["has_ALF_3m"] = bool(af_flags["is_ALF"])
            base["has_AFF_3m"] = bool(af_flags["is_AFF"])
            base["has_VL_top"] = bool(vl_flags["has_VL_breakdown_confirm"])

            entry_label = classify_entry_label(
                is_breakout_predict=False,
                is_pullback_predict=False,
                is_breakout_confirm=af_flags["has_AF_breakout_confirm"],
                is_pullback_confirm=False,
            )
            base["entry_label_3m"] = entry_label
        else:
            base.setdefault("entry_label_3m", "NONE")

        # 추천 스코어
        base["recommend_score"] = calc_recommend_score_for_base(base)

        # trade_candidate / upper_tf_pullback_ok / entry_timing_ok_sim
        cond_trend_box = (
            (daily_trend_state == "UPTREND")
            or (
                daily_trend_state == "BOX_RANGE"
                and daily_price_zone in ("near_low1", "near_low2", "near_low3")
            )
        )
        cond_consolidation = bool(base.get("is_bull_consolidation", False))
        intraday_30m_state = base.get("intraday_trend_state_30m", "UNKNOWN")
        cond_30m = intraday_30m_state in ("UP", "NEUTRAL")

        trade_candidate = cond_trend_box and cond_consolidation and cond_30m
        base["trade_candidate"] = trade_candidate

        upper_tf_pullback_ok = (
            daily_trend_state == "UPTREND"
            and daily_price_zone in ("near_low1", "near_low2", "near_low3", "mid")
            and intraday_30m_state in ("DOWN", "NEUTRAL")
        )
        base["upper_tf_pullback_ok"] = upper_tf_pullback_ok

        entry_timing_ok_sim = (
            trade_candidate and upper_tf_pullback_ok and entry_pattern_ok_3m
        )
        base["entry_timing_ok_sim"] = entry_timing_ok_sim

        # 시나리오 태그
        base["scenario_tag"] = assign_scenario_tag_for_entry(base)

        print(
            "PATTERN_INFO_SIM",
            f"code={base.get('code')} name={base.get('name')}",
            f"trend={base.get('daily_trend_state')} zone={base.get('daily_price_zone')}",
            f"risk_tag={base.get('risk_budget_tag')}",
            f"allowed_long_mode={base.get('allowed_long_mode')}",
            f"is_bull_cons={base.get('is_bull_consolidation')}",
            f"ma5_turn_up={base.get('daily_ma5_turn_up')}",
            f"30m_state={intraday_30m_state}",
            f"trade_candidate={base.get('trade_candidate')}",
            f"upper_tf_pullback_ok={base.get('upper_tf_pullback_ok')}",
            f"entry_pattern_ok_3m={entry_pattern_ok_3m}",
            f"entry_pattern_score_3m={pattern_score_3m}",
            f"entry_timing_ok_sim={entry_timing_ok_sim}",
            f"entry_label_3m={base.get('entry_label_3m')}",
            f"stop={base.get('stop_loss')} target={base.get('target_price')} t2={base.get('target_price_2')}",
            f"mid_box_pos={base.get('mid_term_box_position')}",
            f"score={base.get('recommend_score')}",
        )

    except Exception as e:
        print("build_error", code, repr(e))
        return base

    return base


# ================================
# 종료 후 keeping / 폐기
# ================================


def evaluate_post_trade_keeping(trade: Dict, c: Dict) -> Dict:
    """
    포지션 종료 후 keep/reban 판단.[file:3]
    """
    pnl = trade.get("pnl_pct", 0.0)
    trend = c.get("daily_trend_state", "UNKNOWN")
    box_pos = c.get("mid_term_box_position", "UNKNOWN")
    price_zone = c.get("daily_price_zone", "UNKNOWN")

    keep_days = 0
    reban = False

    # 즉시 폐기
    if price_zone == "below_box" or box_pos == "OUT_OF_BOX" or pnl <= -7.0:
        reban = True

    # keeping 후보
    if pnl >= 0.0 and trend == "UPTREND":
        if box_pos in ("LOW_TO_MID", "MID_TO_HIGH"):
            keep_days = 3  # 필요 시 5로 조정

    return {"keep_days": keep_days, "reban": reban}


# ================================
# 장전/장중/장마감용 함수들
# ================================


def prepare_candidates_before_open(
    client: KiwoomClient,
    external_list: List[Dict],
    watchlist_prev: List[str],
) -> List[Dict]:
    codes = set()

    for row in external_list:
        code = row.get("code")
        if code:
            codes.add(code)

    for code in watchlist_prev:
        codes.add(code)

    raw_list = client.get_top_by_trade_value("000", "0", 80)
    for row in raw_list:
        code = row.get("code")
        if code:
            codes.add(code)

    codes_list = list(codes)
    candidates: List[Dict] = []

    for code in codes_list:
        base = {"code": code, "name": ""}
        built = build_candidate_for_code(client, base)
        candidates.append(built)

    candidates.sort(key=lambda x: x.get("recommend_score", 0), reverse=True)
    return candidates[:MAX_CANDIDATES_TODAY]


def build_tradable_pool_after_open(
    client: KiwoomClient,
    candidates_today: List[Dict],
) -> Dict[str, Dict]:
    tradable: Dict[str, Dict] = {}

    for base in candidates_today:
        code = base.get("code")
        if not code:
            continue
        refreshed = build_candidate_for_code(
            client, {"code": code, "name": base.get("name", "")}
        )
        if is_candidate_valid_for_today(refreshed):
            tradable[code] = refreshed

    return tradable


def intraday_auto_trading_loop(
    client: KiwoomClient,
    tradable_today: Dict[str, Dict],
    account_equity: float,
    max_seconds: int = 30 * 60,
):
    positions: Dict[str, Dict] = {}
    state: Dict[str, str] = {code: "FLAT" for code in tradable_today.keys()}

    start_ts = time.time()
    while time.time() - start_ts <= max_seconds:
        for code, info in list(tradable_today.items()):
            base = {"code": code, "name": info.get("name", "")}
            c = build_candidate_for_code(client, base)

            current_price = c.get("price", 0)
            if current_price <= 0:
                continue

            if code in positions:
                pos = positions[code]
                # 구조/일반 stop
                if current_price <= pos["stop_loss"]:
                    exit_price = current_price
                    pnl_pct = (exit_price / pos["entry_price"] - 1.0) * 100.0
                    print(
                        "AUTO_TRADE_EXIT",
                        "reason=STOP",
                        f"code={code}",
                        f"entry={pos['entry_price']}",
                        f"stop={pos['stop_loss']}",
                        f"cur={current_price}",
                        f"pnl_pct={pnl_pct:.2f}",
                    )
                    post = evaluate_post_trade_keeping(
                        {"pnl_pct": pnl_pct}, c
                    )
                    print(
                        "POST_TRADE",
                        f"code={code}",
                        f"keep_days={post['keep_days']}",
                        f"reban={post['reban']}",
                    )
                    del positions[code]
                    state[code] = "COOLDOWN"
                    continue

                # 1차/2차 익절
                if current_price >= pos["target_price_2"]:
                    exit_price = current_price
                    pnl_pct = (exit_price / pos["entry_price"] - 1.0) * 100.0
                    print(
                        "AUTO_TRADE_EXIT",
                        "reason=TARGET2",
                        f"code={code}",
                        f"entry={pos['entry_price']}",
                        f"t2={pos['target_price_2']}",
                        f"cur={current_price}",
                        f"pnl_pct={pnl_pct:.2f}",
                    )
                    post = evaluate_post_trade_keeping(
                        {"pnl_pct": pnl_pct}, c
                    )
                    print(
                        "POST_TRADE",
                        f"code={code}",
                        f"keep_days={post['keep_days']}",
                        f"reban={post['reban']}",
                    )
                    del positions[code]
                    state[code] = "COOLDOWN"
                    continue

                if current_price >= pos["target_price"] and not pos.get("t1_hit"):
                    # 1차 익절 도달: 일부 익절/스토플 업 (여기서는 로그만)
                    print(
                        "AUTO_TRADE_PARTIAL_EXIT",
                        "reason=TARGET1",
                        f"code={code}",
                        f"entry={pos['entry_price']}",
                        f"t1={pos['target_price']}",
                        f"cur={current_price}",
                    )
                    pos["t1_hit"] = True
                    # 예: stop을 본전 이상으로 올리는 로직을 넣을 수 있음
                    pos["stop_loss"] = max(pos["stop_loss"], pos["entry_price"])

            else:
                if should_open_position_for_code(c, state, positions):
                    qty = compute_position_size(account_equity, c)
                    if qty <= 0:
                        continue
                    print(
                        "AUTO_TRADE_ENTRY",
                        f"code={code}",
                        f"name={c.get('name','')}",
                        f"price={current_price}",
                        f"qty={qty}",
                        f"stop={c.get('stop_loss')}",
                        f"t1={c.get('target_price')}",
                        f"t2={c.get('target_price_2')}",
                        f"label={c.get('entry_label_3m')}",
                        f"scenario={c.get('scenario_tag')}",
                    )
                    positions[code] = {
                        "code": code,
                        "name": c.get("name", ""),
                        "entry_price": current_price,
                        "qty": qty,
                        "stop_loss": c.get("stop_loss", 0),
                        "target_price": c.get("target_price", 0),
                        "target_price_2": c.get("target_price_2", 0),
                        "entry_time": datetime.now(),
                        "scenario_tag": c.get("scenario_tag", "S5_DEFAULT"),
                        "t1_hit": False,
                    }
                    state[code] = "IN_POSITION"

        time.sleep(3)


def build_watchlist_for_next_day(client: KiwoomClient) -> List[str]:
    raw_list = client.get_top_by_trade_value("000", "0", 200)
    candidates: List[Dict] = []

    for row in raw_list:
        code = row.get("code")
        if not code:
            continue
        base = {"code": code, "name": row.get("name", "")}
        built = build_candidate_for_code(client, base)
        candidates.append(built)

    watchlist: List[str] = []

    for c in candidates:
        if c.get("recommend_score", 0) < RECOMMEND_SCORE_CUT_NEXTDAY:
            continue
        if c.get("liquidity_flag") not in MIN_LIQUIDITY_LEVELS:
            continue

        daily_trend = c.get("daily_trend_state", "UNKNOWN")
        daily_zone = c.get("daily_price_zone", "UNKNOWN")

        if daily_trend not in ("UPTREND", "BOX_RANGE"):
            continue
        if daily_zone not in ("near_low1", "near_low2", "near_low3", "mid"):
            continue

        watchlist.append(c.get("code"))
        if len(watchlist) > MAX_WATCHLIST_NEXTDAY:
            watchlist = watchlist[:MAX_WATCHLIST_NEXTDAY]
            break

    return watchlist


# ================================
# RUN: SIM (단독)
# ================================


def run_sim(client: KiwoomClient, extra_code: Optional[str] = None):
    print("simulate (kiwoom_sim + n8n 2차 필터)")

    base_list = get_filtered_top_n_for_sim(client, target_n=30, pool_size=80)
    print("최종 sim 후보(1차 + n8n 2차) 수:", len(base_list))

    n = len(base_list) if base_list else 1
    for idx, c in enumerate(base_list):
        rank_pct = idx / max(n - 1, 1) * 100.0
        c["trade_value_rank_pct"] = rank_pct
        tv = c.get("trade_value", 0) or 0
        if tv >= 5_000_000_000:
            c["liquidity_flag"] = "GOOD"
        elif tv >= 1_000_000_000:
            c["liquidity_flag"] = "NORMAL"
        else:
            c["liquidity_flag"] = "BAD"

    built_list: List[Dict] = []
    for idx, c in enumerate(base_list, start=1):
        print(f"--- SIM_BUILD {idx} {c.get('code')} {c.get('name')}")
        ret5 = c.get("ret5", 0.0) or 0.0
        tv = c.get("trade_value", 0) or 0
        if ret5 <= 10.0 and tv >= 1_000_000:
            c["strategy_type"] = "SCALP"
        else:
            c["strategy_type"] = "TREND"

        build_candidate_for_code(client, c)
        built_list.append(c)

    built_list.sort(key=lambda x: x.get("recommend_score", 0), reverse=True)

    top20 = built_list[:20]
    top10 = built_list[:10]
    top3 = built_list[:3]

    print("=== SCORE TOP 20 (후보) ===")
    for i, c in enumerate(top20, start=1):
        print(
            f"{i:02d}",
            c.get("code"),
            c.get("name"),
            "score",
            c.get("recommend_score"),
            "trend",
            c.get("daily_trend_state"),
            "zone",
            c.get("daily_price_zone"),
            "30m",
            c.get("intraday_trend_state_30m"),
            "allowed",
            c.get("allowed_long_mode"),
            "bull_cons",
            c.get("is_bull_consolidation"),
            "trade_ok",
            c.get("trade_candidate"),
            "entry_timing_ok_sim",
            c.get("entry_timing_ok_sim"),
            "entry_label_3m",
            c.get("entry_label_3m"),
            "total_score",
            c.get("total_score"),
        )

    print("=== SCORE TOP 10 (추천) ===")
    for i, c in enumerate(top10, start=1):
        print(
            f"{i:02d}",
            c.get("code"),
            c.get("name"),
            "score",
            c.get("recommend_score"),
            "trade_ok",
            c.get("trade_candidate"),
            "entry_timing_ok_sim",
            c.get("entry_timing_ok_sim"),
            "entry_label_3m",
            c.get("entry_label_3m"),
            "total_score",
            c.get("total_score"),
        )

    print("=== SCORE TOP 3 (실시간 관리 후보) ===")
    for i, c in enumerate(top3, start=1):
        print(
            f"{i:02d}",
            c.get("code"),
            c.get("name"),
            "score",
            c.get("recommend_score"),
            "trade_ok",
            c.get("trade_candidate"),
            "entry_timing_ok_sim",
            c.get("entry_timing_ok_sim"),
            "entry_label_3m",
            c.get("entry_label_3m"),
            "total_score",
            c.get("total_score"),
        )

    print("simulate 종료 (n8n 2차 필터 + 추천 점수 + entry_timing_ok_sim까지 계산).")


# ================================
# RUN: AUTO
# ================================


def run_auto(client: KiwoomClient):
    print("AUTO MODE START")

    external_list: List[Dict] = []
    watchlist_prev: List[str] = []

    print("[AUTO] 장전 후보 구성 시작")
    candidates_today = prepare_candidates_before_open(client, external_list, watchlist_prev)
    print(f"[AUTO] 장전 후보 수: {len(candidates_today)}")

    print("[AUTO] 장 시작 후 tradable 풀 구성")
    tradable_today = build_tradable_pool_after_open(client, candidates_today)
    print(f"[AUTO] tradable 종목 수: {len(tradable_today)}")

    account_equity = 10_000_000

    print("[AUTO] 장중 루프 시작 (연구용, 30분 제한)")
    intraday_auto_trading_loop(client, tradable_today, account_equity, max_seconds=30 * 60)
    print("[AUTO] 장중 루프 종료")

    print("[AUTO] 다음 날 관심 종목 생성")
    watchlist_next = build_watchlist_for_next_day(client)
    print("[AUTO] 다음 날 관심 종목 코드 리스트:", watchlist_next)

    print("AUTO MODE END")


def main():
    import sys

    client = KiwoomClient()
    if not client.login():
        print("로그인 실패")
        return

    mode = sys.argv[1] if len(sys.argv) > 1 else "simulate"
    if mode == "simulate":
        run_sim(client)
    elif mode == "auto":
        run_auto(client)
    else:
        print("Unknown mode. Use 'simulate' or 'auto'.")


if __name__ == "__main__":
    main()

