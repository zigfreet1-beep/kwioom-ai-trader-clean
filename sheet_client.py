from typing import List, Dict, Tuple
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime

SERVICE_ACCOUNT_FILE = "gcp-stock-swing-service.json"
SPREADSHEET_ID = "1sprn5v0XSAlZ0axhNTfX9MMF37dWWoBaNK_Rv2ElWQs"

WORKSHEET_NAME = "후보종목"
TRADE_JOURNAL_SHEET_NAME = "체결 기록"
RECOMMEND_SHEET_NAME = "추천 기록"
SIM_RESULT_SHEET_NAME = "SIM 결과"  # 시뮬 전용 시트 이름


def _get_worksheet(name: str = WORKSHEET_NAME):
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE,
        scopes=scopes,
    )
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SPREADSHEET_ID)
    ws = sh.worksheet(name)
    return ws


# ================= 후보종목 기록 =================
def append_candidates_to_sheet(candidates: List[Dict]):
    """
    ai_candidates 리스트를 '후보종목' 시트에 한 줄씩 추가한다.

    스키마 (열 기준):
    A:종목코드
    B:종목명
    C:거래대금
    D:시장
    E:현재가
    F:5일선
    G:10일선
    H:20일선
    I:60일선
    J:5일 수익률(%)
    K:10일 수익률(%)
    L:조정폭(최근고점대비%)
    M:손절가
    N:목표가
    O:거래량
    P:후보종목 날짜 (YYYY-MM-DD)
    Q:tech_score
    R:n8n_score
    S:total_score

    이후 열(Z~AJ)은 n8n 검증 결과에서 별도로 채운다.
    AK: tech_score 복사
    AL: n8n_score 복사
    AM: total_score 복사 (update_scores_to_AK_AM 에서 채움)
    """
    if not candidates:
        print("[sheet_client] 후보가 없어 시트에 기록하지 않습니다.")
        return

    try:
        ws = _get_worksheet(WORKSHEET_NAME)
        print("[DEBUG] 후보종목 시트 title:", ws.title)
        before = ws.get_all_values()
        print("[DEBUG] append 전 행 수:", len(before))
    except Exception as e:
        print("[sheet_client] 워크시트 열기 실패:", repr(e))
        return

    today = datetime.now().strftime("%Y-%m-%d")

    print(
        f"[sheet_client] append_candidates_to_sheet 호출, 후보 개수: {len(candidates)}, 날짜: {today}"
    )

    rows = []
    for c in candidates:
        row = [
            c.get("code", ""),             # A
            c.get("name", ""),             # B
            c.get("trade_value", 0),       # C
            c.get("market", ""),           # D
            c.get("price", 0),             # E
            c.get("ma5", 0),               # F
            c.get("ma10", 0),              # G
            c.get("ma20", 0),              # H
            c.get("ma60", 0),              # I
            c.get("ret5", 0),              # J
            c.get("ret10", 0),             # K
            c.get("drawdown_recent", 0),   # L
            c.get("stop_loss", 0),         # M
            c.get("target_price", 0),      # N
            c.get("volume", 0),            # O
            today,                         # P
            c.get("tech_score", 0),        # Q
            c.get("n8n_score", 0),         # R
            c.get("total_score", 0),       # S
        ]
        rows.append(row)

    try:
        print("[DEBUG] 추가할 첫 번째 row:", rows[0])
    except Exception:
        pass

    try:
        ws.append_rows(rows, value_input_option="USER_ENTERED")
        print(f"[sheet_client] 시트에 {len(rows)}개 후보를 추가했습니다.")
        after = ws.get_all_values()
        print("[DEBUG] append 후 행 수:", len(after))
    except Exception as e:
        print("[sheet_client] append_rows 실패:", repr(e))


# ================= SIM 결과 기록 =================
def append_sim_results_to_sheet(rows: List[List]) -> None:
    """
    시뮬레이션 모드에서 만든 진입 rows를 'SIM 결과' 시트에 기록한다.
    기대하는 row 형식(리스트):
    [진입일, 종목코드, 종목명, 진입가, 손절가, 목표가, 진입사유, ..., ..., ...]
    시트 컬럼:
    A: 진입일
    B: 종목코드
    C: 종목명
    D: 진입가
    E: 손절가
    F: 목표가
    G: 진입사유
    H~N: 여유 컬럼
    """
    if not rows:
        print("[sheet_client] 기록할 SIM 결과가 없습니다.")
        return

    try:
        ws = _get_worksheet(SIM_RESULT_SHEET_NAME)
    except Exception as e:
        print("[sheet_client] SIM 결과 워크시트 열기 실패:", repr(e))
        return

    try:
        ws.append_rows(rows, value_input_option="USER_ENTERED")
        print(f"[sheet_client] SIM 결과 시트에 {len(rows)}개 진입 rows를 추가했습니다.")
    except Exception as e:
        print("[sheet_client] append_sim_results_to_sheet append_rows 실패:", repr(e))


# ================= 추천 기록 헬퍼 =================
def get_recommend_rows(limit: int = 10) -> List[List[str]]:
    """
    '추천 기록' 시트에서 최근 행들을 읽어온다.
    첫 행은 헤더라고 가정하고, 헤더를 포함해서 전체 rows를 반환한다.
    limit가 있으면 뒤에서부터 limit개만 잘라 리턴.
    """
    try:
        ws = _get_worksheet(RECOMMEND_SHEET_NAME)
    except Exception as e:
        print("[sheet_client] 추천 기록 워크시트 열기 실패:", repr(e))
        return []

    rows = ws.get_all_values()
    print(f"[sheet_client] 추천 기록 {len(rows)}행 읽음")

    if limit is not None and len(rows) > limit:
        return rows[-limit:]
    return rows


def update_recommend_rows(rows: List[List[str]]) -> None:
    """
    eval 모드에서 계산한 D+5, D+10 수익률(N,O열)을
    '추천 기록' 시트의 마지막 len(rows)개 행에 그대로 반영한다.
    - N열: D+5 수익률 (%)
    - O열: D+10 수익률 (%)
    - P열: 실제 손익 (원 또는 %) (지금은 그대로 두거나 빈 값 사용)
    """
    if not rows:
        print("[sheet_client] 업데이트할 추천 행이 없습니다.")
        return

    try:
        ws = _get_worksheet(RECOMMEND_SHEET_NAME)
    except Exception as e:
        print("[sheet_client] 추천 기록 워크시트 열기 실패:", repr(e))
        return

    all_rows = ws.get_all_values()
    total = len(all_rows)
    if total == 0:
        print("[sheet_client] 추천 기록 시트가 비어 있습니다.")
        return

    start_row = total - len(rows) + 1
    end_row = total

    value_range = f"N{start_row}:P{end_row}"
    values = []
    for r in rows:
        n_val = r[13] if len(r) > 13 else ""
        o_val = r[14] if len(r) > 14 else ""
        p_val = r[15] if len(r) > 15 else ""
        values.append([n_val, o_val, p_val])

    try:
        ws.update(value_range, values, value_input_option="USER_ENTERED")
        print(f"[sheet_client] 추천 기록 {value_range} 업데이트 완료")
    except Exception as e:
        print("[sheet_client] update_recommend_rows 실패:", repr(e))


# ================= 당일 매매일지 기록 =================
def append_trades_to_sheet(account_no: str, summary: Dict, trades: List[Dict]) -> None:
    """
    '체결 기록' 시트에 종목별 당일 체결 내역을 기록한다.
    시트 컬럼:
    A:날짜
    B:종목명
    C:종목코드
    D:금일매수 평균가
    E:금일매수 수량
    F:매입금액
    G:금일매도 평균가
    H:금일매도 수량
    I:매도금액
    J:수수료+제세금
    K:손익금액
    L:수익률(%)
    """
    try:
        ws = _get_worksheet(TRADE_JOURNAL_SHEET_NAME)
    except Exception as e:
        print("[sheet_client] 체결 기록 워크시트 열기 실패:", repr(e))
        return

    today = datetime.now().strftime("%Y-%m-%d")

    rows: List[List] = []

    for d in trades:
        raw_return = d.get("return", 0.0)
        try:
            ret_val = float(raw_return)
        except Exception:
            ret_val = 0.0

        row = [
            today,                     # A 날짜
            d.get("name", ""),         # B 종목명
            d.get("code", ""),         # C 종목코드
            d.get("buy_price", 0),     # D 금일매수 평균가
            d.get("buy_qty", 0),       # E 금일매수 수량
            d.get("buy_amount", 0),    # F 매입금액
            d.get("sell_price", 0),    # G 금일매도 평균가
            d.get("sell_qty", 0),      # H 금일매도 수량
            d.get("sell_amount", 0),   # I 매도금액
            d.get("fee_tax", 0),       # J 수수료+제세금
            d.get("pl_amount", 0),     # K 손익금액
            ret_val,                   # L 수익률(%)
        ]
        rows.append(row)

    if not rows:
        print("[sheet_client] 기록할 체결 내역이 없습니다.")
        return

    try:
        ws.append_rows(rows, value_input_option="USER_ENTERED")
        print(f"[sheet_client] 체결 기록 시트에 details {len(trades)}건 추가했습니다.")
    except Exception as e:
        print("[sheet_client] append_trades_to_sheet append_rows 실패:", repr(e))


# ================= 체결 통계 (손실비율/평균수익률) =================
def calculate_and_write_trade_stats() -> None:
    """
    '체결 기록' 시트 전체를 읽어서 통계를 계산한 뒤 A1:C2에 작성.
    """
    try:
        ws = _get_worksheet(TRADE_JOURNAL_SHEET_NAME)
    except Exception as e:
        print("[sheet_client][stats] 체결 기록 워크시트 열기 실패:", repr(e))
        return

    try:
        all_rows = ws.get_all_values()
    except Exception as e:
        print("[sheet_client][stats] get_all_values 실패:", repr(e))
        return

    if len(all_rows) < 3:
        print("[sheet_client][stats] 통계를 계산할 데이터가 부족합니다.")
        return

    data_rows = all_rows[2:]
    if not data_rows:
        print("[sheet_client][stats] 거래 데이터가 없습니다.")
        return

    today_str = datetime.now().strftime("%Y-%m-%d")

    total_trades = 0
    win_count = 0
    lose_count = 0
    total_return = 0.0

    today_trades = 0
    today_wins = 0
    today_loses = 0

    for row in data_rows:
        date_str = row[0] if len(row) > 0 else ""
        # L열 수익률 → index 11
        ret_str = row[11] if len(row) > 11 else ""

        if not date_str or not ret_str:
            continue

        try:
            ret_val = float(ret_str)
        except ValueError:
            continue

        total_trades += 1
        total_return += ret_val
        if ret_val >= 0:
            win_count += 1
        else:
            lose_count += 1

        if date_str.strip() == today_str:
            today_trades += 1
            if ret_val >= 0:
                today_wins += 1
            else:
                today_loses += 1

    if total_trades == 0:
        print("[sheet_client][stats] 유효한 거래 데이터가 없습니다.")
        return

    avg_return = total_return / total_trades

    loss_bias = 0.0
    if total_trades > 0:
        loss_bias = (lose_count - win_count) / total_trades * 100.0
        loss_bias = -loss_bias

    today_loss_bias = 0.0
    if today_trades > 0:
        today_loss_bias = (today_loses - today_wins) / today_trades * 100.0
        today_loss_bias = -today_loss_bias

    print(
        f"[sheet_client][stats] 전체 평균수익률={avg_return:.2f}%, "
        f"전체손실비율={loss_bias:.2f}%, 오늘손실비율={today_loss_bias:.2f}%"
    )

    try:
        ws.update([["전체손실비율(%)", "전체평균수익률(%)", "오늘손실비율(%)"]], "A1:C1")
        ws.update(
            [[f"{loss_bias:.2f}", f"{avg_return:.2f}", f"{today_loss_bias:.2f}"]],
            "A2:C2",
        )
        print("[sheet_client][stats] 통계가 A1:C2에 업데이트되었습니다.")
    except Exception as e:
        print("[sheet_client][stats] 통계 업데이트 실패:", repr(e))


# ================= 후보종목 시트 업데이트 (n8n 검증 결과) =================
def _get_all_candidate_rows() -> List[List[str]]:
    """
    '후보종목' 시트 전체 rows 반환 (헤더 포함).
    """
    try:
        ws = _get_worksheet(WORKSHEET_NAME)
    except Exception as e:
        print("[sheet_client] 후보종목 워크시트 열기 실패:", repr(e))
        return []
    try:
        return ws.get_all_values()
    except Exception as e:
        print("[sheet_client] 후보종목 get_all_values 실패:", repr(e))
        return []


def _find_candidate_row_index_by_code(
    all_rows: List[List[str]], code: str
) -> int | None:
    """
    후보종목 시트에서 종목코드(A열)가 code인
    '마지막(가장 아래) 1개' 행의 1-based row index 반환.
    헤더가 1행이라고 가정.
    """
    if not code:
        return None

    last_idx = None
    for idx, row in enumerate(all_rows, start=1):
        if len(row) > 0 and row[0] == str(code):
            last_idx = idx

    return last_idx


def update_candidates_with_n8n_results(n8n_results: List[Dict]) -> None:
    """
    n8n Webhook 검증 결과(JSON 배열)를 '후보종목' 시트 Z~AJ 열에 반영한다.

    Z : Final_PER
    AA: Final_PBR
    AB: financial_score
    AC: volatility_score
    AD: disclosure_risk
    AE: 검증일 (워크플로 돌린 날짜)
    AF: 검증상태 (예: OK / REJECT / WATCH)
    AG: 검증코멘트 (워크플로 요약 한 줄)
    AH: Final_Price (또는 NaverPrice)
    AI: final_market_cap
    AJ: final_roe
    """
    if not n8n_results:
        print("[sheet_client] n8n 결과가 없어 후보 시트 업데이트를 건너뜁니다.")
        return

    try:
        ws = _get_worksheet(WORKSHEET_NAME)
    except Exception as e:
        print("[sheet_client] 후보종목 워크시트 열기 실패:", repr(e))
        return

    all_rows = _get_all_candidate_rows()
    if not all_rows:
        print("[sheet_client] 후보종목 시트가 비어 있습니다.")
        return

    updates: List[Tuple[int, List]] = []
    today = datetime.now().strftime("%Y-%m-%d")

    for r in n8n_results:
        code = r.get("code") or r.get("stockCode")
        row_idx = _find_candidate_row_index_by_code(all_rows, code)
        if row_idx is None:
            continue

        nav_price = r.get("NaverPrice")
        final_price = r.get("Final_Price")
        price_value = nav_price or final_price

        values = [
            r.get("Final_PER"),           # Z
            r.get("Final_PBR"),           # AA
            r.get("financial_score"),     # AB
            r.get("volatility_score"),    # AC
            r.get("disclosure_risk"),     # AD
            today,                        # AE
            "OK",                         # AF
            "",                           # AG
            price_value,                  # AH
            r.get("final_market_cap"),    # AI
            r.get("final_roe", ""),       # AJ
        ]
        updates.append((row_idx, values))

    if not updates:
        print("[sheet_client] 코드 매칭되는 행이 없어 업데이트할 내용이 없습니다.")
        return

    try:
        for row_idx, values in updates:
            cell_range = f"Z{row_idx}:AJ{row_idx}"
            ws.update(cell_range, [values], value_input_option="USER_ENTERED")
        print(f"[sheet_client] 후보종목 시트 {len(updates)}개 행(Z~AJ) 업데이트 완료.")
    except Exception as e:
        print("[sheet_client] update_candidates_with_n8n_results 실패:", repr(e))


# ================= 후보종목 시트 점수 복사 (AK~AM) =================
def update_scores_to_AK_AM(candidates: List[Dict]) -> List[int]:
    """
    후보종목 시트에서 code(A열)를 기준으로
    AK: tech_score
    AL: n8n_score
    AM: total_score
    를 업데이트하고,
    실제로 업데이트한 시트 row index 리스트를 반환한다.
    """
    if not candidates:
        print("[sheet_client] AK~AM 업데이트 대상 후보가 없습니다.")
        return []

    try:
        ws = _get_worksheet(WORKSHEET_NAME)
    except Exception as e:
        print("[sheet_client] 후보종목 워크시트 열기 실패:", repr(e))
        return []

    all_rows = _get_all_candidate_rows()
    if not all_rows:
        print("[sheet_client] 후보종목 시트가 비어 있습니다.")
        return []

    updates: List[Tuple[int, List]] = []
    updated_row_indices: List[int] = []

    for c in candidates:
        code = str(c.get("code", ""))
        if not code:
            continue

        row_idx = _find_candidate_row_index_by_code(all_rows, code)
        if row_idx is None:
            continue

        tech = c.get("tech_score", 0)
        n8n = c.get("n8n_score", 0)
        total = c.get("total_score", 0)

        values = [
            tech,   # AK
            n8n,    # AL
            total,  # AM
        ]
        updates.append((row_idx, values))
        updated_row_indices.append(row_idx)

    if not updates:
        print("[sheet_client] AK~AM에 쓸 코드가 없습니다.")
        return []

    try:
        for row_idx, values in updates:
            cell_range = f"AK{row_idx}:AM{row_idx}"
            ws.update(cell_range, [values], value_input_option="USER_ENTERED")
        print(f"[sheet_client] 후보종목 시트 {len(updates)}개 행(AK~AM) 업데이트 완료.")
    except Exception as e:
        print("[sheet_client] update_scores_to_AK_AM 실패:", repr(e))

    return updated_row_indices


# ================= 후보종목 시트 AM 기준 부분 정렬 =================
def sort_specific_rows_by_AM_desc(row_indices: List[int]) -> None:
    """
    전달받은 row_indices(1-based 시트 row 번호)만,
    AM(total_score) 기준 내림차순으로 재배치한다.
    - 헤더/다른 날짜 행은 건드리지 않음.
    """
    if not row_indices:
        print("[sheet_client] 정렬할 row index가 없습니다.")
        return

    try:
        ws = _get_worksheet(WORKSHEET_NAME)
    except Exception as e:
        print("[sheet_client] 후보종목 워크시트 열기 실패:", repr(e))
        return

    rows: List[List[str]] = []
    for r in row_indices:
        try:
            row = ws.row_values(r)
        except Exception as e:
            print(f"[sheet_client] row {r} 읽기 실패:", repr(e))
            row = []
        rows.append(row)

    if not rows:
        print("[sheet_client] 정렬 대상 행 데이터가 없습니다.")
        return

    def _parse_total(row: List[str]) -> float:
        # AM = 39번째 열(1-based), index 38
        if len(row) <= 38:
            return -9999.0
        val = row[38]
        try:
            return float(val)
        except Exception:
            return -9999.0

    rows_sorted = sorted(rows, key=_parse_total, reverse=True)

    try:
        for r, row_vals in zip(row_indices, rows_sorted):
            range_name = f"A{r}:AM{r}"
            ws.update(range_name, [row_vals], value_input_option="USER_ENTERED")
        print(f"[sheet_client] 지정된 {len(row_indices)}개 행을 AM 기준으로 재정렬했습니다.")
    except Exception as e:
        print("[sheet_client] sort_specific_rows_by_AM_desc 실패:", repr(e))
