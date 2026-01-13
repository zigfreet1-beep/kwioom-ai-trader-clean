from typing import List, Dict

# ------------------------------
# 공통: 단순 이동평균
# ------------------------------

def _sma(values: List[float], window: int) -> List[float]:
    if window <= 0:
        return []
    sma: List[float] = []
    for i in range(len(values)):
        if i + 1 < window:
            sma.append(0.0)
        else:
            window_vals = values[i + 1 - window:i + 1]
            sma.append(sum(window_vals) / len(window_vals) if window_vals else 0.0)
    return sma

# ------------------------------
# 1-1. 일봉 추세 상태 정의
# ------------------------------

def detect_trend_state(daily_ohlc: List[Dict], up_down_lookback: int = 3) -> str:
    """
    daily_ohlc: [{ 'open':..., 'high':..., 'low':..., 'close':... }, ...]
    return: 'UP_TREND' | 'DOWN_TREND' | 'BOX_RANGE' | 'NEUTRAL'
    """
    closes = [float(c.get("close", 0)) for c in daily_ohlc]
    if len(closes) < 20:
        return "NEUTRAL"

    ma5 = _sma(closes, 5)
    ma20 = _sma(closes, 20)

    def is_up_trend() -> bool:
        # 5일선이 20일선 위
        if ma5[-1] <= ma20[-1]:
            return False
        # 5일선 최근 3일 연속 상승
        if len(ma5) < up_down_lookback + 1:
            return False
        for i in range(-up_down_lookback, 0):
            if ma5[i] <= ma5[i - 1]:
                return False
        # 종가가 5일선 위에 3일 연속
        for i in range(-up_down_lookback, 0):
            if closes[i] <= ma5[i]:
                return False
        return True

    def is_down_trend() -> bool:
        # 5일선이 20일선 아래
        if ma5[-1] >= ma20[-1]:
            return False
        if len(ma5) < up_down_lookback + 1:
            return False
        # 5일선 최근 3일 연속 하락
        for i in range(-up_down_lookback, 0):
            if ma5[i] >= ma5[i - 1]:
                return False
        # 종가가 5일선 아래에 3일 연속
        for i in range(-up_down_lookback, 0):
            if closes[i] >= ma5[i]:
                return False
        return True

    if is_up_trend():
        return "UP_TREND"
    if is_down_trend():
        return "DOWN_TREND"

    # BOX_RANGE (단기) 판정: 최근 10일 박스 + 이평 기울기 작음
    recent = daily_ohlc[-10:]
    highs = [float(c.get("high", 0)) for c in recent]
    lows = [float(c.get("low", 0)) for c in recent]
    if not highs or not lows:
        return "NEUTRAL"

    hi = max(highs)
    lo = min(lows)
    mid = (hi + lo) / 2.0
    if mid == 0:
        return "NEUTRAL"

    max_dev = max(abs(x - mid) / mid for x in highs + lows)

    if len(ma5) >= 2 and len(ma20) >= 2:
        slope5 = abs(ma5[-1] - ma5[-2]) / ma5[-2] if ma5[-2] != 0 else 0.0
        slope20 = abs(ma20[-1] - ma20[-2]) / ma20[-2] if ma20[-2] != 0 else 0.0
    else:
        slope5 = slope20 = 1.0

    if max_dev <= 0.03 and slope5 < 0.001 and slope20 < 0.001:
        return "BOX_RANGE"

    return "NEUTRAL"

# ------------------------------
# 1-2, 1-3. 일봉 박스 + 레벨 계산
# ------------------------------

def compute_box_levels(daily_ohlc: List[Dict], n_days: int = 5) -> Dict:
    """
    최근 n_days 일봉으로 box_low_D, box_high_D, mid_D, range_D와
    near_low1~3, near_high1~3, mid 존, box_top 레벨 경계 계산.
    """
    if len(daily_ohlc) < n_days:
        return {}

    recent = daily_ohlc[-n_days:]
    highs = [float(c.get("high", 0)) for c in recent]
    lows = [float(c.get("low", 0)) for c in recent]
    if not highs or not lows:
        return {}

    box_low = min(lows)
    box_high = max(highs)
    if box_high <= box_low:
        return {}

    mid = (box_low + box_high) / 2.0
    range_d = box_high - box_low

    levels: Dict[str, float] = {
        "box_low_D": box_low,
        "box_high_D": box_high,
        "mid_D": mid,
        "range_D": range_d,
    }

    levels.update({
        "near_low1_min": box_low,
        "near_low1_max": box_low + 0.15 * range_d,

        "near_low2_min": box_low + 0.15 * range_d,
        "near_low2_max": box_low + 0.30 * range_d,

        "near_low3_min": box_low + 0.30 * range_d,
        "near_low3_max": box_low + 0.45 * range_d,

        "mid_min": mid - 0.05 * range_d,
        "mid_max": mid + 0.05 * range_d,

        "near_high1_min": box_low + 0.55 * range_d,
        "near_high1_max": box_low + 0.70 * range_d,

        "near_high2_min": box_low + 0.70 * range_d,
        "near_high2_max": box_low + 0.85 * range_d,

        "near_high3_min": box_low + 0.85 * range_d,
        "near_high3_max": box_high,

        "box_top": box_high,
    })

    return levels

def classify_price_zone(price: float, box_levels: Dict) -> str:
    """
    주어진 price가 박스 내 어떤 존에 속하는지 라벨링.
    """
    if not box_levels:
        return "UNKNOWN"

    p = float(price)
    bl = box_levels

    if p < bl["box_low_D"] or p > bl["box_high_D"]:
        return "OUT_OF_BOX"

    if bl["near_low1_min"] <= p < bl["near_low1_max"]:
        return "near_low1"
    if bl["near_low2_min"] <= p < bl["near_low2_max"]:
        return "near_low2"
    if bl["near_low3_min"] <= p < bl["near_low3_max"]:
        return "near_low3"
    if bl["mid_min"] <= p <= bl["mid_max"]:
        return "mid"
    if bl["near_high1_min"] <= p < bl["near_high1_max"]:
        return "near_high1"
    if bl["near_high2_min"] <= p < bl["near_high2_max"]:
        return "near_high2"
    if bl["near_high3_min"] <= p <= bl["near_high3_max"]:
        return "near_high3"
    if abs(p - bl["box_top"]) < 1e-8:
        return "box_top"

    # 박스 안이긴 한데 위 구간에 안 걸리는 경우
    return "INSIDE_BOX"

# ------------------------------
# 상승 + 수렴 태깅
# ------------------------------

def tag_uptrend_convergence(daily_ohlc: List[Dict]) -> bool:
    """
    trend_state == UP_TREND 이면서
    - 5/20 이평 간격이 줄어들거나
    - 5일선 기울기가 음 → 양으로 막 바뀐 구간이면 True.
    """
    closes = [float(c.get("close", 0)) for c in daily_ohlc]
    if len(closes) < 21:
        return False

    ma5 = _sma(closes, 5)
    ma20 = _sma(closes, 20)
    trend = detect_trend_state(daily_ohlc)
    if trend != "UP_TREND":
        return False

    gap_prev = abs(ma5[-2] - ma20[-2])
    gap_curr = abs(ma5[-1] - ma20[-1])
    converging = gap_curr <= gap_prev

    if len(ma5) >= 3:
        slope_prev = ma5[-2] - ma5[-3]
        slope_curr = ma5[-1] - ma5[-2]
        slope_turning = (slope_prev < 0) and (slope_curr >= 0)
    else:
        slope_turning = False

    return converging or slope_turning
