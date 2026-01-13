import time
import json
import requests
from openai import OpenAI

# ====== Google Sheets 연동 ======
import gspread
from google.oauth2.service_account import Credentials

# ===================== 설정 =====================

# 1. 주식 분석용 n8n Webhook URL (데이터 전송 및 결과 수신)
# (기존 UUID 주소 유지)
N8N_WEBHOOK_URL = "https://zigfreet.app.n8n.cloud/webhook/8abaaa0d-f910-4424-b675-15a1afd5bd47"

# 2. 리포트 메일 발송용 n8n Webhook URL (단순 발송 트리거)
# [수정 완료] 기존 UUID가 아닌, 리포트 전용 경로(swing-report)로 변경
REPORT_WEBHOOK_URL = "https://zigfreet.app.n8n.cloud/webhook/swing-report"

# OpenAI 설정 (지금은 실제 호출 안 씀)
OPENAI_API_KEY = "sk-proj-..."  # 실제 키는 그대로 두면 됨
client = OpenAI(api_key=OPENAI_API_KEY)

SYSTEM_PROMPT = """당신은 한국 주식 단기 스윙 트레이더를 돕는 보조 분석가입니다.
투자 자문이 아니라 '특징 요약 + 유의점'을 간단히 정리하는 역할만 합니다.
과도한 확신, 목표 수익률, 구체적인 매수가/손절가는 말하지 마세요.
현재 제공된 데이터(종목명, 코드, 현재가, 거래대금, 시장구분, 각종 지표)만 기반으로 이야기해야 하며,
추가적인 재무 수치나 뉴스는 '가정'으로 만들어내지 마세요.
"""

USER_PROMPT_TEMPLATE = """... (사용 안 해도 그대로 두기)"""

# ====== Google Sheets 설정 ======
GOOGLE_SERVICE_ACCOUNT_FILE = r"e:\워크플로워\gcp-stock-swing-service.json"

SPREADSHEET_NAME = "주식_스윙후보_자동화"
RECORD_SHEET_NAME = "추천 기록"

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# ===================== Google Sheets 헬퍼 =====================

def get_gsheet_client() -> gspread.Client:
    creds = Credentials.from_service_account_file(
        GOOGLE_SERVICE_ACCOUNT_FILE,
        scopes=GOOGLE_SCOPES,
    )
    gc = gspread.authorize(creds)
    return gc

def append_recommend_records(candidates, trade_date_str: str) -> None:
    """
    candidates 리스트를 '추천 기록' 시트에 한 줄씩 append.
    """
    gc = get_gsheet_client()
    sh = gc.open(SPREADSHEET_NAME)
    ws = sh.worksheet(RECORD_SHEET_NAME)

    rows = []
    for c in candidates:
        code = c.get("code", "")
        name = c.get("name", "")
        price = c.get("price", 0)
        ret5 = c.get("ret5", 0.0)
        ret10 = c.get("ret10", 0.0)
        dd = c.get("drawdown_recent", 0.0)
        ma20 = c.get("ma20", 0.0)
        ma60 = c.get("ma60", 0.0)

        day_high = c.get("high", "")
        day_low = c.get("low", "")

        row = [
            trade_date_str,  # A: 날짜
            code,            # B: 종목코드
            name,            # C: 종목명
            price,           # D: 기준가
            price,           # E: 당일 종가
            0.0,             # F: 누적 수익률 (초기 0)
            day_high,        # G: 장중 최고
            day_low,         # H: 장중 최저
            ret5,            # I: 5일 수익률
            ret10,           # J: 10일 수익률
            dd,              # K: 조정폭
            ma20,            # L: 20일선
            ma60,            # M: 60일선
            "",              # N: 손절·목표 달성 여부
            "",              # O: 보유/청산 상태
        ]
        rows.append(row)

    if rows:
        ws.append_rows(rows, value_input_option="USER_ENTERED")
        print(f"✅ 추천기록 시트에 {len(rows)}개 종목 기록 추가 완료")

# ===================== AI 요약 생성 (HTML 카드 레이아웃) =====================

def generate_ai_swing_summary(
    candidates,
    start_date: str = "2025년 12월 01일",
    end_date: str = "2025년 12월 20일",
) -> str:
    """
    후보 리스트를 받아
    - 상단: 전체 시장 요약
    - 하단: 종목별 카드(div) 목록
    형태의 HTML 문자열을 만든다.
    """
    if not candidates:
        empty_html = """
        <div style="font-size:13px; line-height:1.4; color:#222;">
          <p style="margin:0 0 2px 0;">
            오늘 조건을 만족하는 스윙 후보가 없습니다.
          </p>
          <p style="margin:0;">
            시장 변동성이 낮거나 거래대금이 분산된 상태일 수 있습니다.
          </p>
        </div>
        """
        return empty_html.strip()

    # ---- 시장 전체 통계 ----
    avg_trade = sum(c.get("trade_value", 0) for c in candidates) / len(candidates)
    avg_ret5 = sum(c.get("ret5", 0.0) for c in candidates) / len(candidates)
    avg_ret10 = sum(c.get("ret10", 0.0) for c in candidates) / len(candidates)

    if avg_trade > 1_000_000:
        market_trade_sentence = (
            "후보군 기준으로 거래대금이 매우 풍부한 편이며, 단기 매매 자금 유입이 뚜렷합니다."
        )
    elif avg_trade > 500_000:
        market_trade_sentence = (
            "후보군 기준으로 거래대금이 양호한 편으로, 스윙 매매가 가능한 유동성이 확보된 상태입니다."
        )
    else:
        market_trade_sentence = (
            "후보군 기준 거래대금이 다소 약한 편이라, 체결·호가 간 갭에 유의할 필요가 있습니다."
        )

    if avg_ret10 > 10:
        market_momentum_sentence = (
            "최근 10일 기준 단기 상승 모멘텀이 강한 종목 비중이 높아, 과열 구간 진입 여부를 함께 체크해야 합니다."
        )
    elif avg_ret10 > 0:
        market_momentum_sentence = (
            "최근 10일 기준 완만한 상승 흐름을 보이는 종목이 많아, 추세 추종형 스윙에 유리한 환경입니다."
        )
    elif avg_ret10 > -10:
        market_momentum_sentence = (
            "최근 10일 기준 보합~완만한 조정 구간으로, 눌림 매수 관점에서 개별 종목 선별이 중요한 구간입니다."
        )
    else:
        market_momentum_sentence = (
            "최근 10일 기준 하락 조정이 큰 종목 비중이 높아, 반등 시점보다는 리스크 관리에 더 초점을 둘 필요가 있습니다."
        )

    # ---- 종목별 코멘트 ----
    def build_stock_comment(c: dict) -> str:
        price = c.get("price", 0)
        ma20 = c.get("ma20", 0.0)
        ma60 = c.get("ma60", 0.0)
        ret5 = c.get("ret5", 0.0)
        ret10 = c.get("ret10", 0.0)
        dd = c.get("drawdown_recent", 0.0)
        volume = c.get("volume", 0)
        trade_value = c.get("trade_value", 0)
        stop_loss = c.get("stop_loss", 0)
        target_price = c.get("target_price", 0)

        if ma20 == 0 or ma60 == 0:
            trend_part = "이동평균선 데이터가 부족해 중·단기 추세는 명확히 판단하기 어렵지만,"
        else:
            if price >= ma20 and ma20 >= ma60:
                trend_part = "20·60일선 위의 전형적인 상승 추세 구간에 놓여 있지만,"
            elif price >= ma20 and ma20 < ma60:
                trend_part = "단기 반등 과정에서 60일선 돌파 여부를 재차 확인해야 하지만,"
            elif price < ma20 and ma20 >= ma60:
                trend_part = "상승 추세 내 단기 조정 구간에 있는 상황에서,"
            else:
                trend_part = "중기 하락 추세에 속해 있어 추세적인 반등보다는 리스크 관리가 우선인 상황에서,"

        if dd <= -15:
            dd_part = (
                f" 최근 5·10일 수익률이 모두 {ret5:.2f}% / {ret10:.2f}% 수준으로 "
                f"박스권 횡보를 보이는 가운데 직전 고점 대비 약 {abs(dd):.0f}% 이상 깊게 조정된, "
                "낙폭 과대 구간에 위치한 종목입니다."
            )
        elif dd <= -5:
            dd_part = (
                f" 최근 5·10일 수익률이 {ret5:.2f}% / {ret10:.2f}% 수준인 가운데 "
                f"직전 고점 대비 {abs(dd):.0f}% 내외의 눌림이 진행된 상태입니다."
            )
        elif dd >= 5:
            dd_part = (
                f" 최근 5·10일 수익률이 {ret5:.2f}% / {ret10:.2f}%로 양호한 편이며, "
                "직전 고점을 다시 높여가는 구간에 있습니다."
            )
        else:
            dd_part = (
                f" 최근 5·10일 수익률이 {ret5:.2f}% / {ret10:.2f}% 수준으로 "
                "뚜렷한 방향성 없이 박스권에 머물러 있습니다."
            )

        first_sentence = trend_part + dd_part

        if volume > 10_000_000:
            vol_core = "매우 풍부한 거래량이 동반되고 있어"
        elif volume > 1_000_000:
            vol_core = "양호한 수준의 거래량이 유지되고 있어"
        else:
            vol_core = "거래량이 많지 않아"

        second_sentence = (
            f"다만 약 {volume:,.0f}주 수준의 {vol_core} "
            f"거래대금 역시 {trade_value:,.0f}원 규모로 유입되고 있어 "
            "시장의 관심과 유동성은 비교적 충분한 편입니다."
        )

        if stop_loss > 0 and target_price > 0:
            risk_sentence = (
                f"손절은 대략 {stop_loss:,.0f}원 부근 이탈 시를 기준으로 관리하고, "
                f"단기 목표 구간은 {target_price:,.0f}원 부근으로 설정하는 보수적인 스윙 관점이 적절해 보입니다."
            )
        else:
            risk_sentence = (
                "손절·목표 가격은 최근 저점과 전고점, 변동성을 감안해 별도로 설정할 필요가 있습니다."
            )

        return first_sentence + "<br>" + second_sentence + "<br>" + risk_sentence

    def build_stock_block(c: dict, index: int) -> str:
        name = c.get("name", "")
        code = c.get("code", "")
        price = c.get("price", 0)
        trade_value = c.get("trade_value", 0)
        volume = c.get("volume", 0)
        ma20 = c.get("ma20", 0.0)
        ma60 = c.get("ma60", 0.0)
        ret5 = c.get("ret5", 0.0)
        ret10 = c.get("ret10", 0.0)
        dd = c.get("drawdown_recent", 0.0)
        stop_loss = c.get("stop_loss", 0)
        target_price = c.get("target_price", 0)

        line_price = (
            f"현재가 {price:,.0f}원, "
            f"거래대금 {trade_value:,.0f}원, "
            f"거래량 {volume:,.0f}주"
        )

        line_returns = (
            f"5일 수익률 {ret5:.2f}%, "
            f"10일 수익률 {ret10:.2f}%, "
            f"최근 고점 대비 {dd:.2f}%"
        )

        line_ma = f"20일선 {ma20:,.0f}원, 60일선 {ma60:,.0f}원"

        if stop_loss > 0 and target_price > 0:
            line_risk = (
                f"손절가 {stop_loss:,.0f}원, "
                f"목표가 {target_price:,.0f}원"
            )
        else:
            line_risk = "손절가·목표가는 별도 전략에 따라 설정이 필요합니다."

        comment = build_stock_comment(c)

        card_html = f"""
        <div style="margin:4px 0; padding:4px 6px; border:1px solid #ddd; border-radius:4px;">
          <div style="font-weight:bold; margin-bottom:1px; line-height:1.3;">
            {index}. {name}({code})
          </div>
          <div style="font-size:12px; color:#555; margin-bottom:1px; line-height:1.3;">
            분석기간: {start_date} ~ {end_date}
          </div>
          <div style="font-size:12px; margin-bottom:0; line-height:1.3%;">
            {line_price}
          </div>
          <div style="font-size:12px; margin-bottom:0; line-height:1.3%;">
            {line_returns}
          </div>
          <div style="font-size:12px; margin-bottom:0; color:#555; line-height:1.3%;">
            {line_ma}
          </div>
          <div style="font-size:12px; margin-bottom:1px; color:#555; line-height:1.3%;">
            {line_risk}
          </div>
          <div style="font-size:12px; line-height:1.4; margin-top:2px;">
            <span style="font-weight:bold;">AI 분석:</span><br>
            {comment}
          </div>
        </div>
        """
        return card_html

    stock_cards_html = [build_stock_block(c, idx) for idx, c in enumerate(candidates, start=1)]

    final_html = f"""
    <div style="font-size:13px; line-height:1.4; color:#222;">
      <p style="margin:4px 0 2px 0; font-weight:bold;">[전체 시장 요약]</p>
      <p style="margin:0 0 2px 0;">
        {market_trade_sentence}
      </p>
      <p style="margin:0 0 4px 0;">
        {market_momentum_sentence}
      </p>

      <p style="margin:4px 0 2px 0; font-weight:bold;">[종목별 상세 카드]</p>
      {''.join(stock_cards_html)}
    </div>
    """
    return final_html.strip()

# ===================== n8n 전송 (주식요약 API 워크플로) =====================

def send_to_n8n(candidates, top5=None) -> str:
    """
    후보 종목 리스트 + Top5 코드 + AI 요약(HTML 카드)을 n8n Webhook으로 전송.
    top5: AM(total_score) 기준 최종 5개 리스트 (없으면 None)
    """
    ai_summary = generate_ai_swing_summary(candidates)

    # Top5 코드 배열 생성
    top5_codes = []
    if top5:
        for c in top5:
            code = str(c.get("code") or "").zfill(6)
            if code:
                top5_codes.append(code)

    payload = {
        "timestamp": int(time.time()),
        "source": "kiwoom",
        "candidates": candidates,
        "ai_swing_summary": ai_summary,
        "top5_codes": top5_codes,
    }

    print("🚀 n8n으로 스윙 후보 종목 데이터 전송")
    print(f"   URL: {N8N_WEBHOOK_URL}")
    print(f"   종목 수: {len(candidates)}, top5_codes: {top5_codes}")

    headers = {"Content-Type": "application/json; charset=utf-8"}
    resp = requests.post(
        N8N_WEBHOOK_URL,
        headers=headers,
        data=json.dumps(payload),
    )

    print(f"✅ 전송 결과: {resp.status_code}")
    print(f"응답 내용: {resp.text[:500]}")

    return resp.text

# ===================== Top5 리포트 메일 전송 =====================

def send_swing_report(top5, trade_date_str: str):
    """
    최종 Top5 리스트로 리포트 HTML을 만들고,
    리포트용 n8n Webhook으로 전송해 메일 발송을 트리거한다.
    """
    html = generate_ai_swing_summary(
        candidates=top5,
        start_date=trade_date_str,
        end_date=trade_date_str,
    )
    subject = f"[스윙] {trade_date_str} Top5 리포트"

    payload = {
        "trade_date": trade_date_str,
        "subject": subject,
        "html": html,
    }

    try:
        print("📨 리포트 Webhook 호출:", REPORT_WEBHOOK_URL)
        resp = requests.post(REPORT_WEBHOOK_URL, json=payload, timeout=20)
        print("📨 리포트 Webhook 응답:", resp.status_code, resp.text[:200])
    except Exception as e:
        print("❌ 리포트 Webhook 호출 실패:", e)