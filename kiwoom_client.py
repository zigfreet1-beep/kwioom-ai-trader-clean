import sys
import json
from typing import List, Dict
from datetime import datetime

from PyQt5.QtWidgets import QApplication
from PyQt5.QAxContainer import QAxWidget
from PyQt5.QtCore import QEventLoop, QTimer


class KiwoomClient:
    def __init__(self):
        # 1. QApplication 생성
        self.app = QApplication(sys.argv)
        # 2. OCX 객체 생성
        self.ocx = QAxWidget("KHOPENAPI.KHOpenAPICtrl.1")

        # 로그인/ TR 대기용 이벤트 루프
        self.login_event_loop = QEventLoop()
        self.tr_event_loop = QEventLoop()

        # TR 결과 저장용
        self.tr_data: List[Dict] = []

        # 이벤트 연결
        self.ocx.OnEventConnect.connect(self._handler_login)
        self.ocx.OnReceiveTrData.connect(self._handler_tr_data)

    # ---------------- 계좌 목록 조회 ----------------
    def get_accounts(self) -> List[str]:
        """
        로그인된 계정에서 조회 가능한 계좌번호 목록을 반환.
        (하이픈 없이; 예: ['81166622', ...])
        """
        accounts = self.ocx.dynamicCall("GetLoginInfo(QString)", "ACCNO")
        acc_list = accounts.strip().split(";")
        return [a for a in acc_list if a]

    # ---------------- 로그인 ----------------
    def login(self) -> bool:
        print("[KiwoomClient] 로그인 시도...")
        ret = self.ocx.dynamicCall("CommConnect()")

        if ret == 0:
            print("로그인 창 요청 성공. 대기 중...")
            self.login_event_loop.exec_()  # 결과 대기
            return True
        else:
            print(f"로그인 요청 실패: {ret}")
            return False

    def _handler_login(self, err_code):
        if err_code == 0:
            print("로그인 성공!")
        else:
            print(f"로그인 실패 에러코드: {err_code}")

        self.login_event_loop.exit()

    # ---------------- 공통 TR 요청 (+타임아웃) ----------------
    def request_tr(
        self,
        rqname: str,
        trcode: str,
        screen_no: str = "0186",
        timeout_ms: int = 5000,
    ):
        """
        TR 공통 요청 함수.
        - timeout_ms 내에 OnReceiveTrData가 오지 않으면 빈 결과를 반환하고 계속 진행.
        """
        self.tr_data = []

        # CommRqData 호출
        self.ocx.dynamicCall(
            "CommRqData(QString, QString, int, QString)",
            rqname,
            trcode,
            0,
            screen_no,
        )

        # 타임아웃 타이머 설정
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(self.tr_event_loop.quit)
        timer.start(timeout_ms)

        # 응답 또는 타임아웃까지 대기
        self.tr_event_loop.exec_()

        if timer.isActive():
            # 정상 응답 → 타이머 정지
            timer.stop()
        else:
            # 타임아웃 발생
            print(
                f"[KiwoomClient] TR 타임아웃 발생: rqname={rqname}, trcode={trcode}"
            )

        return self.tr_data

    def _handler_tr_data(
        self,
        scr_no,
        rqname,
        trcode,
        recordname,
        prev_next,
        data_len,
        err_code,
        msg1,
        msg2,
    ):
        """TR 데이터 수신 핸들러"""
        trcode = trcode.strip().lower()

        # ---------------- 거래대금 상위요청 ----------------
        if trcode == "opt10032":
            rows = self.ocx.dynamicCall(
                "GetRepeatCnt(QString, QString)", trcode, rqname
            )
            result: List[Dict] = []

            for i in range(rows):
                code = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "종목코드",
                    )
                    .strip()
                )
                name = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "종목명",
                    )
                    .strip()
                )
                price = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "현재가",
                    )
                    .strip()
                )
                value = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "거래대금",
                    )
                    .strip()
                )

                # 숫자 변환 (부호/콤마 제거)
                try:
                    price_i = int(
                        price.replace("+", "").replace("-", "").replace(",", "")
                    )
                except ValueError:
                    price_i = 0
                try:
                    value_i = int(
                        value.replace("+", "").replace("-", "").replace(",", "")
                    )
                except ValueError:
                    value_i = 0

                result.append(
                    {
                        "code": code,
                        "name": name,
                        "price": price_i,
                        "trade_value": value_i,
                        # market은 아래 get_top_by_trade_value에서 채움
                    }
                )

            self.tr_data = result

        # ---------------- 주식일봉차트조회요청 ----------------
        elif trcode == "opt10081":
            rows = self.ocx.dynamicCall(
                "GetRepeatCnt(QString, QString)", trcode, rqname
            )
            result: List[Dict] = []

            def to_int(x: str) -> int:
                try:
                    return int(
                        x.replace("+", "").replace("-", "").replace(",", "")
                    )
                except Exception:
                    return 0

            for i in range(rows):
                date = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "일자",
                    )
                    .strip()
                )
                open_ = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "시가",
                    )
                    .strip()
                )
                high = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "고가",
                    )
                    .strip()
                )
                low = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "저가",
                    )
                    .strip()
                )
                close = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "현재가",
                    )
                    .strip()
                )
                volume = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "거래량",
                    )
                    .strip()
                )

                result.append(
                    {
                        "date": date,
                        "open": to_int(open_),
                        "high": to_int(high),
                        "low": to_int(low),
                        "close": to_int(close),
                        "volume": to_int(volume),
                    }
                )

            self.tr_data = result

        # ---------------- 주식분봉차트조회요청 (30분/3분 봉) ----------------
        elif trcode == "opt10080":
            # NOTE:
            #  - rqname을 통해 30분 요청인지 3분 요청인지 구분 (예: '분봉30분', '분봉3분')
            #  - 시간단위 필드는 opt10080 기준: '체결시간', '현재가', '시가', '고가', '저가', '거래량' 등 사용
            rows = self.ocx.dynamicCall(
                "GetRepeatCnt(QString, QString)", trcode, rqname
            )
            result: List[Dict] = []

            def to_int(x: str) -> int:
                try:
                    return int(
                        x.replace("+", "").replace("-", "").replace(",", "")
                    )
                except Exception:
                    return 0

            for i in range(rows):
                dt_str = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "체결시간",
                    )
                    .strip()
                )
                open_ = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "시가",
                    )
                    .strip()
                )
                high = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "고가",
                    )
                    .strip()
                )
                low = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "저가",
                    )
                    .strip()
                )
                close = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "현재가",
                    )
                    .strip()
                )
                volume = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "거래량",
                    )
                    .strip()
                )

                result.append(
                    {
                        "datetime": dt_str,   # YYYYMMDDHHMM? 형태
                        "open": to_int(open_),
                        "high": to_int(high),
                        "low": to_int(low),
                        "close": to_int(close),
                        "volume": to_int(volume),
                    }
                )

            self.tr_data = result

        # ---------------- 0919 기업분석 (예: opt10001 계열) ----------------
        elif trcode == "opt10001":  # 실제 사용하는 TR코드로 맞춰서 변경
            def to_int(x: str) -> int:
                try:
                    return int(
                        x.replace("+", "").replace("-", "").replace(",", "")
                    )
                except Exception:
                    return 0

            def to_float(x: str) -> float:
                try:
                    return float(
                        x.replace("%", "").replace(",", "")
                    )
                except Exception:
                    return 0.0

            code = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "종목코드",
                )
                .strip()
            )
            name = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "종목명",
                )
                .strip()
            )

            per = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "PER",
                )
                .strip()
            )
            pbr = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "PBR",
                )
                .strip()
            )
            eps = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "EPS",
                )
                .strip()
            )
            bps = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "BPS",
                )
                .strip()
            )
            roe = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "ROE",
                )
                .strip()
            )
            market_cap = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "시가총액",
                )
                .strip()
            )
            debt_ratio = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "부채비율",
                )
                .strip()
            )

            self.tr_data = {
                "code": code,
                "name": name,
                "per": to_float(per),
                "pbr": to_float(pbr),
                "eps": to_int(eps),
                "bps": to_int(bps),
                "roe": to_float(roe),
                "market_cap": to_int(market_cap),
                "debt_ratio": to_float(debt_ratio),
            }

        # ---------------- 당일매매일지 요청 (opt10170) ----------------
        elif trcode == "opt10170":
            # 싱글: 계좌 요약
            def to_int_abs(x: str) -> int:
                """부호 제거 숫자 (총매수/매도, 수수료 등 절대값 항목)."""
                try:
                    return int(
                        x.replace("+", "").replace("-", "").replace(",", "")
                    )
                except Exception:
                    return 0

            def to_int_signed(x: str) -> int:
                """부호 유지 숫자 (정산금액, 손익금액 등)."""
                try:
                    return int(x.replace(",", ""))
                except Exception:
                    return 0

            def to_float(x: str) -> float:
                try:
                    return float(
                        x.replace("%", "").replace(",", "")
                    )
                except Exception:
                    return 0.0

            total_sell = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "총매도금액",
                )
                .strip()
            )
            total_buy = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "총매수금액",
                )
                .strip()
            )
            total_fee = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "총수수료_세금",
                )
                .strip()
            )
            total_settle = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "총정산금액",
                )
                .strip()
            )
            total_pl = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "총손익금액",
                )
                .strip()
            )
            total_ret = (
                self.ocx.dynamicCall(
                    "GetCommData(QString, QString, int, QString)",
                    trcode,
                    rqname,
                    0,
                    "총수익률",
                )
                .strip()
            )

            summary = {
                "total_sell_amount": to_int_abs(total_sell),
                "total_buy_amount": to_int_abs(total_buy),
                "total_fee_tax": to_int_abs(total_fee),
                "total_settle_amount": to_int_signed(total_settle),
                "total_pl": to_int_signed(total_pl),
                "total_return": to_float(total_ret),
            }

            # 멀티: 종목별 내역
            rows = self.ocx.dynamicCall(
                "GetRepeatCnt(QString, QString)", trcode, rqname
            )
            details: List[Dict] = []

            for i in range(rows):
                name = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "종목명",
                    )
                    .strip()
                )
                code = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "종목코드",
                    )
                    .strip()
                )

                buy_price = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "매수평균가",
                    )
                    .strip()
                )
                buy_qty = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "매수수량",
                    )
                    .strip()
                )
                buy_amount = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "매수금액",
                    )
                    .strip()
                )

                sell_price = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "매도평균가",
                    )
                    .strip()
                )
                sell_qty = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "매도수량",
                    )
                    .strip()
                )
                sell_amount = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "매도금액",
                    )
                    .strip()
                )

                fee_tax = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "수수료_제세금",
                    )
                    .strip()
                )
                pl_amount = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "손익금액",
                    )
                    .strip()
                )
                ret = (
                    self.ocx.dynamicCall(
                        "GetCommData(QString, QString, int, QString)",
                        trcode,
                        rqname,
                        i,
                        "수익률",
                    )
                    .strip()
                )

                details.append(
                    {
                        "name": name,
                        "code": code,
                        "buy_price": to_int_abs(buy_price),
                        "buy_qty": to_int_abs(buy_qty),
                        "buy_amount": to_int_abs(buy_amount),
                        "sell_price": to_int_abs(sell_price),
                        "sell_qty": to_int_abs(sell_qty),
                        "sell_amount": to_int_abs(sell_amount),
                        "fee_tax": to_int_abs(fee_tax),
                        "pl_amount": to_int_signed(pl_amount),
                        "return": to_float(ret),
                    }
                )

            self.tr_data = {
                "summary": summary,
                "details": details,
            }

        # 어떤 TR이든 응답을 받으면 루프 해제
        self.tr_event_loop.exit()

    # ---------------- 거래대금 상위 전용 ----------------
    def get_top_by_trade_value(
        self, market_code: str = "000", per_filter: str = "0", limit: int = 20
    ) -> List[Dict]:
        """
        OPT10032 거래대금상위요청
        market_code: 000 전체, 001 코스피, 101 코스닥 등
        per_filter : 0 전체
        """

        # 입력값 세팅
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "시장구분",
            market_code,
        )
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "PER구분",
            per_filter,
        )

        data = self.request_tr("거래대금상위요청", "opt10032")

        # 종목코드 끝자리로 KOSPI / KOSDAQ 추정
        for d in data:
            code = d.get("code", "")
            if code and code[-1].isdigit():
                if code[-1] == "0":
                    d["market"] = "KOSPI"
                else:
                    d["market"] = "KOSDAQ"
            else:
                d["market"] = "UNKNOWN"

        top = data[:limit]
        print(f"[KiwoomClient] 거래대금 상위 {len(top)}개 수신")
        return top

    # ---------------- 일봉 데이터 조회(OPT10081) ----------------
    def get_daily_candles(self, code: str, count: int = 60) -> List[Dict]:
        """
        OPT10081 주식일봉차트조회요청
        code : 종목코드 (예: '005930')
        count: 가져올 최대 개수 (최근 일봉 기준, 최대 600)
        반환: [{date, open, high, low, close, volume}, ...]
        """

        # 입력값 세팅
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "종목코드",
            code,
        )

        # 기준일자: 오늘 날짜
        today_str = datetime.now().strftime("%Y%m%d")
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "기준일자",
            today_str,
        )

        # 수정주가: 1 (권리락 반영)
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "수정주가구분",
            "1",
        )

        data = self.request_tr("주식일봉차트조회", "opt10081")

        if count is not None and len(data) > count:
            data = data[-count:]

        print(f"[KiwoomClient] {code} 일봉 {len(data)}개 수신")
        return data

    # ---------------- 분봉 데이터 조회(OPT10080) - 30분/3분 공용 ----------------
    def get_minute_candles(
        self,
        code: str,
        interval_min: int = 3,
        count: int = 200,
    ) -> List[Dict]:
        """
        OPT10080 주식분봉차트조회요청 (공용 함수)

        code         : 종목코드 (예: '005930')
        interval_min : 분봉 단위 (예: 3, 5, 10, 30 등)
        count        : 가져올 최대 개수

        반환: [{datetime, open, high, low, close, volume}, ...]
        """
        print(f"[KiwoomClient] get_minute_candles 호출: code={code}, interval={interval_min}분")

        # 입력값 세팅
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "종목코드",
            code,
        )
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "틱범위",
            str(interval_min),
        )
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "수정주가구분",
            "1",
        )

        rqname = f"분봉{interval_min}분"
        data = self.request_tr(rqname, "opt10080")

        if not isinstance(data, list):
            print(f"[KiwoomClient] get_minute_candles 결과 비정상 타입: {type(data)}")
            return []

        if count is not None and len(data) > count:
            data = data[-count:]

        print(
            f"[KiwoomClient] {code} {interval_min}분봉 {len(data)}개 수신"
        )
        return data

    # 헬퍼: 30분/3분 전용 래퍼
    def get_30m_candles(self, code: str, count: int = 200) -> List[Dict]:
        """30분 봉 래퍼."""
        return self.get_minute_candles(code, interval_min=30, count=count)

    def get_3m_candles(self, code: str, count: int = 200) -> List[Dict]:
        """3분 봉 래퍼."""
        return self.get_minute_candles(code, interval_min=3, count=count)

    # ---------------- 0919 기업분석: 재무 기초 정보 ----------------
    def get_fundamental_0919(self, code: str) -> Dict:
        """
        0919(또는 opt10001 계열)에서 PER, PBR, ROE, 시가총액, 부채비율 등 기본 재무를 조회.
        code : 종목코드 (예: '005930')
        """
        print(f"[KiwoomClient] get_fundamental_0919 호출: {code}")

        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "종목코드",
            code,
        )

        data = self.request_tr("기업분석", "opt10001")  # 실제 TR코드에 맞게 조정

        if not data:
            print(
                f"[KiwoomClient] get_fundamental_0919 실패: 데이터 없음 ({code})"
            )
            return {
                "code": code,
                "name": code,
                "per": 0.0,
                "pbr": 0.0,
                "eps": 0,
                "bps": 0,
                "roe": 0.0,
                "market_cap": 0,
                "debt_ratio": 0.0,
            }

        print(f"[KiwoomClient] get_fundamental_0919 결과: {data}")
        return data

    # ---------------- 단일 종목 기본 정보 ----------------
    def get_basic_info(self, code: str) -> Dict:
        """
        단일 종목 기본 정보 조회용 간단 메서드.
        - 현재가, 거래량을 이용해 거래대금 추정
        - 이름/시장 정보는 일봉 데이터에 없으면 코드/UNKNOWN 으로 대체
        """
        print(f"[KiwoomClient] get_basic_info 호출: {code}")
        candles = self.get_daily_candles(code, 1)  # 최근 1개만
        if not candles:
            print(
                f"[KiwoomClient] get_basic_info 실패: 일봉 없음 ({code})"
            )
            return {
                "code": code,
                "name": code,
                "price": 0,
                "trade_value": 0,
                "market": "UNKNOWN",
            }

        last = candles[-1]
        price = last.get("close", 0)
        volume = last.get("volume", 0)
        trade_value = price * volume

        info = {
            "code": code,
            "name": last.get("name", code),  # 일봉에 없으면 코드로 대체
            "price": price,
            "trade_value": trade_value,
            "market": last.get("market", "UNKNOWN"),
        }
        print(f"[KiwoomClient] get_basic_info 결과: {info}")
        return info

    # ---------------- 당일매매일지 요청 (opt10170) ----------------
    def get_today_trade_journal(self, account_no: str) -> Dict:
        """
        opt10170 당일매매일지 요청.
        account_no : 계좌번호 (하이픈 없이 문자열)
        반환:
        {
          "summary": {...},
          "details": [ {...}, ... ]
        }
        """

        # 입력값 세팅
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "계좌번호",
            account_no,
        )
        # 전체 / 매도 / 매수 구분: "0" 전체
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "전체구분",
            "0",
        )
        # 매매구분: 0 전체
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "매매구분",
            "0",
        )
        # 종목코드 공란 = 전체
        self.ocx.dynamicCall(
            "SetInputValue(QString, QString)",
            "종목코드",
            "",
        )

        data = self.request_tr("당일매매일지요청", "opt10170")
        print(
            f"[KiwoomClient] 당일매매일지 summary={data['summary']}, details={len(data['details'])}건"
        )
        return data


if __name__ == "__main__":
    print("=== kiwoom_client.py 시작 ===")
    client = KiwoomClient()
    ok = client.login()

    if ok:
        # 1) 계좌목록부터 확인
        accounts = client.get_accounts()
        print("로그인된 계좌목록:", accounts)

        # 2) 첫 번째 계좌로 당일매매일지 테스트
        if accounts:
            acc = accounts[0]
            print("테스트 계좌:", acc)
            journal = client.get_today_trade_journal(acc)
            print(json.dumps(journal, ensure_ascii=False, indent=2))
        else:
            print("조회 가능한 계좌가 없습니다.")
    else:
        print("로그인 실패, 종료합니다.")
