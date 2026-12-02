# 중국 개방 바스켓 트래커 — 엔터·미디어·화장품·게임(+여행·면세) 4섹터 로테이션
# Colab: !pip install pykrx  |  GitHub Actions: .github/workflows/china-board-data.yml (OUT_DIR=data)
# 출력(CSV, utf-8): rot_rrg, rot_corr, rot_breadth, rot_events, rot_flows, rot_stocks, rot_valuation, rot_short, etf_ohlcv, etf_holdings (.csv)
#  → 한한령·판호 테마 모니터 보드의 Sources에서 같은 이름의 샘플 파일을 교체하면 됩니다.
import datetime as dt
import json
import os
import traceback
import numpy as np
import pandas as pd

SECTORS = {
    "엔터": {"352820": "하이브", "035900": "JYP Ent.", "041510": "에스엠", "122870": "와이지엔터"},
    "미디어": {"035760": "CJ ENM", "253450": "스튜디오드래곤", "034120": "SBS"},
    "화장품": {"090430": "아모레퍼시픽", "051900": "LG생활건강", "192820": "코스맥스",
              "161890": "한국콜마", "278470": "에이피알"},
    "게임": {"036570": "엔씨소프트", "259960": "크래프톤", "251270": "넷마블",
            "112040": "위메이드", "293490": "카카오게임즈"},
    "여행·면세": {"008770": "호텔신라", "034230": "파라다이스"},
}
BENCH = "1001"            # 코스피
EVENTS = [                # (날짜, 이름) — 재료일을 계속 추가하세요
    ("2025-02-20", "한한령 해제 기대 1차"),
    ("2025-11-03", "APEC 한중 정상회담"),
    ("2026-11-18", "한중 FTA 후속협상 타결"),
]
WINDOW = 20               # RRG·상관·이평 창(거래일)
MOM = 5                   # RS 모멘텀 변화 기간
LOOKBACK_DAYS = 500       # 다운로드 기간(달력일)
TRAIL = 10                # RRG 꼬리 길이(거래일)
BREADTH_DAYS = 60
# ETF 순위 레이스(보드)의 ETF 이름. 보드 표의 'ETF' 열과 똑같이 적어야 클릭 차트가 연결됩니다.
ETF_NAMES = [
    "HANARO Fn K-POP&미디어", "KODEX 인버스", "KODEX 200선물인버스2X", "KODEX 웹툰&드라마", "TIGER 화장품",
    "SOL 화장품TOP3플러스", "KIWOOM 의료AI", "TIGER 여행레저", "KODEX 코스닥150선물인버스", "KODEX 바이오",
    "TIGER 중국소비테마", "TIMEFOLIO K바이오액티브", "KODEX 미디어&엔터테인먼트", "TIGER 경기방어", "TIGER 인터넷TOP10",
    "PLUS 우주항공&UAM", "KODEX K-로봇 액티브", "TIGER 바이오 TOP 10", "TIGER 의료기기", "KODEX 게임산업",
]
# 이름이 바뀌었거나 매칭이 애매한 ETF는 코드를 직접 지정 (실행 결과에 '코드 못 찾음'이 뜨면 여기에 추가)
ETF_CODES = {
    "HANARO Fn K-POP&미디어": "395290",
    "KODEX 미디어&엔터테인먼트": "266360",   # 현재 공식명 'KODEX K콘텐츠'로 변경됨
    "KODEX 웹툰&드라마": "395150",
    "TIGER 화장품": "228790",
    "TIGER 여행레저": "228800",
    "KODEX 인버스": "114800",
}
ETF_DAYS = 120            # 차트에 보낼 거래일 수
VAL_YEARS = 3              # 밸류에이션 밴드 기간(년)
CATCHUP_GAP = -5.0         # 섹터 평균 대비 20일 수익률 갭(%p) 이하면 후발 후보
EVENT_WINDOWS = [("D-5~D-1", -5, -1), ("D0", 0, 0), ("D0~D+4", 0, 4), ("D0~D+19", 0, 19)]


# ---------- 데이터 ----------
def fetch_closes(start, end):
    from pykrx import stock
    closes = {}
    for sec, members in SECTORS.items():
        for code, name in members.items():
            df = stock.get_market_ohlcv(start, end, code)
            if len(df):
                closes[(sec, name)] = df["종가"].astype(float)
    px = pd.DataFrame(closes)
    px.columns = pd.MultiIndex.from_tuples(px.columns, names=["섹터", "종목"])
    bench = stock.get_index_ohlcv(start, end, BENCH)["종가"].astype(float)
    idx = px.index.intersection(bench.index)
    return px.loc[idx].sort_index(), bench.loc[idx].sort_index()


def _members():
    for sec, members in SECTORS.items():
        for code, name in members.items():
            yield sec, code, name


def fetch_flows(start, end):
    """종목별 일간 투자자별 순매수 대금(원)."""
    from pykrx import stock
    out = {}
    for sec, code, name in _members():
        try:
            df = stock.get_market_trading_value_by_date(start, end, code)
        except Exception as e:
            print("수급 실패", name, e); continue
        if len(df):
            out[(sec, name)] = df[[c for c in ["외국인합계", "기관합계", "개인"] if c in df.columns]]
    return out


def fetch_fundamentals(start, end):
    """종목별 일간 PER·PBR (pykrx는 후행 지표)."""
    from pykrx import stock
    out = {}
    for sec, code, name in _members():
        try:
            df = stock.get_market_fundamental(start, end, code)
        except Exception as e:
            print("밸류 실패", name, e); continue
        if len(df):
            out[(sec, name)] = df[["PER", "PBR"]].astype(float)
    return out


def fetch_short(start, end):
    """종목별 공매도 잔고 비중(%). KRX 공시 특성상 2거래일 늦습니다."""
    from pykrx import stock
    out = {}
    for sec, code, name in _members():
        try:
            df = stock.get_shorting_balance_by_date(start, end, code)
        except Exception as e:
            print("공매도 실패", name, e); continue
        if len(df) and "비중" in df.columns:
            out[(sec, name)] = df["비중"].astype(float)
    return out


def _norm(t):
    return "".join(str(t).lower().replace("&", "").replace("·", "").split())


def resolve_etf_codes(names, date):
    """보드의 ETF 이름 → KRX 종목코드. ETF_CODES 우선, 없으면 공식 이름과 공백 무시 비교."""
    from pykrx import stock
    out = dict(ETF_CODES)
    pool = {t: _norm(stock.get_etf_ticker_name(t)) for t in stock.get_etf_ticker_list(date)}
    for n in names:
        if n in out:
            continue
        key = _norm(n)
        hits = [t for t, nm in pool.items() if nm == key] or [t for t, nm in pool.items() if key in nm or nm in key]
        if hits:
            out[n] = sorted(hits, key=lambda t: abs(len(pool[t]) - len(key)))[0]
        else:
            print("ETF 코드 못 찾음:", n, "→ ETF_CODES에 직접 넣으세요")
    return out


def fetch_etf_ohlcv(start, end, codes=None):
    from pykrx import stock
    codes = codes or resolve_etf_codes(ETF_NAMES, end)
    out = {}
    for n, code in codes.items():
        try:
            df = stock.get_etf_ohlcv_by_date(start, end, code)
        except Exception as e:
            print("pykrx ETF 시세 실패 → 네이버로 재시도", n, e)
            df = pd.DataFrame()
        if not len(df):
            try:
                df = naver_ohlcv(code, start, end)
            except Exception as e:
                print("네이버 ETF 시세 실패", n, e); continue
        if len(df):
            out[n] = df[["시가", "고가", "저가", "종가", "거래량"]].astype(float)
    return out


def fetch_etf_holdings(codes, date):
    """ETF 구성종목(PDF): 종목코드·종목명·비중(%)·금액(원). 선물·현금은 이름이 코드 그대로 남을 수 있습니다."""
    from pykrx import stock
    rows = []
    for n, code in codes.items():
        try:
            df = stock.get_etf_portfolio_deposit_file(code, date)
        except Exception as e:
            print("구성종목 실패", n, e); continue
        if df is None or not len(df):
            continue
        df = df.copy()
        if "비중" in df.columns:
            df = df.sort_values("비중", ascending=False)
        for i, (t, r) in enumerate(df.iterrows(), 1):
            try:
                nm = stock.get_market_ticker_name(t)
                nm = nm if isinstance(nm, str) and nm else str(t)
            except Exception:
                nm = str(t)
            rows.append({"ETF": n, "순번": i, "종목코드": str(t), "종목명": nm,
                         "비중(%)": round(float(r.get("비중", np.nan)), 2) if pd.notna(r.get("비중", np.nan)) else None,
                         "금액(원)": int(r["금액"]) if "금액" in r and pd.notna(r["금액"]) else None,
                         "기준일": pd.Timestamp(date).strftime("%Y-%m-%d")})
    return pd.DataFrame(rows)


# ---------- 네이버 대체 경로 (pykrx가 막힐 때) ----------
_H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/150 Safari/537.36",
      "Referer": "https://finance.naver.com/"}


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except Exception:
        return np.nan


def naver_ohlcv(code, start, end):
    """api.stock.naver.com 일봉 → DataFrame(시가·고가·저가·종가·거래량)."""
    import requests
    url = f"https://api.stock.naver.com/chart/domestic/item/{code}/day?startDateTime={start}&endDateTime={end}"
    d = requests.get(url, headers=_H, timeout=20).json()
    items = d if isinstance(d, list) else (d.get("priceInfos") or d.get("items") or d.get("result") or [])
    rows = {}
    for x in items:
        day = str(x.get("localDate") or x.get("localTradedAt") or "")[:10].replace("-", "")
        if len(day) != 8:
            continue
        rows[pd.Timestamp(day)] = {"시가": _num(x.get("openPrice")), "고가": _num(x.get("highPrice")),
                                   "저가": _num(x.get("lowPrice")), "종가": _num(x.get("closePrice")),
                                   "거래량": _num(x.get("accumulatedTradingVolume"))}
    return pd.DataFrame.from_dict(rows, orient="index").sort_index()


# ---------- 계산 ----------
def sector_returns(px):
    """섹터별 동일가중 일간수익률(상장 전 종목은 자동 제외)."""
    r = px.pct_change(fill_method=None)
    return r.T.groupby(level="섹터").mean().T.dropna(how="all")


def sector_index(sec_ret):
    return (1 + sec_ret.fillna(0)).cumprod() * 100


def rrg(sec_idx, bench, w=WINDOW, m=MOM):
    rs = sec_idx.div(bench.reindex(sec_idx.index) / bench.reindex(sec_idx.index).iloc[0] * 100, axis=0) * 100
    ratio = 100 + (rs - rs.rolling(w).mean()) / rs.rolling(w).std()
    roc = ratio.diff(m)
    mom = 100 + (roc - roc.rolling(w).mean()) / roc.rolling(w).std()
    out = []
    for sec in sec_idx.columns:
        d = pd.DataFrame({"RS_Ratio": ratio[sec], "RS_Momentum": mom[sec]}).dropna().tail(TRAIL)
        for day, row in d.iterrows():
            q = ("Leading" if row.RS_Ratio >= 100 and row.RS_Momentum >= 100 else
                 "Weakening" if row.RS_Ratio >= 100 else
                 "Lagging" if row.RS_Momentum < 100 else "Improving")
            out.append({"날짜": day.strftime("%Y-%m-%d"), "섹터": sec,
                        "RS_Ratio": round(row.RS_Ratio, 3), "RS_Momentum": round(row.RS_Momentum, 3), "사분면": q})
    return pd.DataFrame(out)


def co_movement(sec_ret, w=WINDOW):
    """4섹터(여행·면세 제외) 일간수익률의 롤링 평균 쌍별 상관."""
    core = sec_ret[[c for c in sec_ret.columns if c != "여행·면세"]].dropna()
    vals = []
    for i in range(w, len(core) + 1):
        c = core.iloc[i - w:i].corr().values
        vals.append((core.index[i - 1], c[np.triu_indices_from(c, 1)].mean()))
    s = pd.Series(dict(vals))
    return pd.DataFrame({"날짜": s.index.strftime("%Y-%m-%d"), "동조성": s.round(3).values}).tail(120)


def breadth(px, w=WINDOW, days=BREADTH_DAYS):
    above = (px > px.rolling(w).mean()).astype(float).where(px.notna())
    pct = above.T.groupby(level="섹터").mean().T * 100
    pct = pct.iloc[w:].tail(days)
    long = pct.reset_index().melt(id_vars=pct.index.name or "index", var_name="섹터", value_name="20일선위비율")
    long = long.rename(columns={long.columns[0]: "날짜"})
    long["날짜"] = pd.to_datetime(long["날짜"]).dt.strftime("%Y-%m-%d")
    long["20일선위비율"] = long["20일선위비율"].round(1)
    return long.dropna()


def event_study(sec_ret, bench):
    ex = sec_ret.sub(bench.pct_change().reindex(sec_ret.index), axis=0)
    out = []
    for d, name in EVENTS:
        d = pd.Timestamp(d)
        pos = ex.index.searchsorted(d)           # 당일(휴장이면 다음 거래일)
        if pos >= len(ex.index):
            continue
        for label, a, b in EVENT_WINDOWS:
            lo, hi = pos + a, pos + b
            if lo < 0 or hi >= len(ex.index):
                continue
            car = (1 + ex.iloc[lo:hi + 1]).prod() - 1
            for sec, v in car.items():
                if pd.notna(v):
                    out.append({"이벤트": name, "날짜": d.strftime("%Y-%m-%d"), "섹터": sec,
                                "구간": label, "초과수익률(%)": round(v * 100, 2)})
    return pd.DataFrame(out)


def flows_summary(flows):
    """섹터·투자자별 5일·20일 누적 순매수(억원)."""
    rows = []
    by_sec = {}
    for (sec, name), df in flows.items():
        by_sec.setdefault(sec, []).append(df)
    for sec, dfs in by_sec.items():
        tot = pd.concat(dfs).fillna(0).groupby(level=0).sum()
        tot = tot.sort_index()
        for who in tot.columns:
            label = {"외국인합계": "외국인", "기관합계": "기관"}.get(who, who)
            rows.append({"섹터": sec, "주체": label,
                         "5일(억원)": round(tot[who].tail(5).sum() / 1e8, 1),
                         "20일(억원)": round(tot[who].tail(20).sum() / 1e8, 1)})
    return pd.DataFrame(rows)


def stock_table(px, w=WINDOW):
    """종목별 20일 수익률, 20일선 이격도, 52주 고점 대비, 섹터 평균 대비 갭과 후발 후보 표시."""
    last = px.ffill().iloc[-1]
    r20 = (px.ffill().iloc[-1] / px.ffill().iloc[-1 - w] - 1) * 100
    ma = px.rolling(w).mean().iloc[-1]
    gap_ma = (last / ma - 1) * 100
    hi52 = px.tail(250).max()
    from_hi = (last / hi52 - 1) * 100
    rows = []
    for (sec, name) in px.columns:
        sec_avg = r20[sec].mean()
        g = r20[(sec, name)] - sec_avg
        cand = (sec_avg > 0) and (g <= CATCHUP_GAP) and (gap_ma[(sec, name)] >= -3)
        rows.append({"섹터": sec, "종목": name, "20일수익률(%)": round(r20[(sec, name)], 1),
                     "섹터평균대비(%p)": round(g, 1), "20일선이격(%)": round(gap_ma[(sec, name)], 1),
                     "52주고점대비(%)": round(from_hi[(sec, name)], 1), "후발후보": "Y" if cand else "N"})
    return pd.DataFrame(rows).dropna()


def valuation_table(fund):
    """현재 PBR·PER과 최근 VAL_YEARS년 분포 내 백분위(낮을수록 싸다). PER은 양수 구간만."""
    rows = []
    for (sec, name), df in fund.items():
        pbr = df["PBR"].replace(0, np.nan).dropna()
        per = df["PER"].where(df["PER"] > 0).dropna()
        if pbr.empty:
            continue
        rec = {"섹터": sec, "종목": name, "PBR": round(pbr.iloc[-1], 2),
               "PBR백분위": round((pbr <= pbr.iloc[-1]).mean() * 100, 0)}
        if len(per) and df["PER"].iloc[-1] > 0:
            rec.update({"PER": round(per.iloc[-1], 1), "PER백분위": round((per <= per.iloc[-1]).mean() * 100, 0)})
        else:
            rec.update({"PER": None, "PER백분위": None})
        rows.append(rec)
    return pd.DataFrame(rows)


def short_table(short):
    rows = []
    for (sec, name), s in short.items():
        s = s.dropna()
        if len(s) < 2:
            continue
        prev = s.iloc[-21] if len(s) > 20 else s.iloc[0]
        rows.append({"섹터": sec, "종목": name, "기준일": s.index[-1].strftime("%Y-%m-%d"),
                     "공매도잔고비중(%)": round(s.iloc[-1], 2), "20일전(%)": round(prev, 2),
                     "변화(%p)": round(s.iloc[-1] - prev, 2)})
    return pd.DataFrame(rows)


def etf_indicators(ohlcv, days=ETF_DAYS):
    """ETF별 20일 이동평균, 20일 롤링 VWAP(전형가×거래량), RSI14(와일더)."""
    rows = []
    for name, df in ohlcv.items():
        d = df.copy().sort_index()
        d["MA20"] = d["종가"].rolling(20).mean()
        tp = (d["고가"] + d["저가"] + d["종가"]) / 3
        d["VWAP20"] = (tp * d["거래량"]).rolling(20).sum() / d["거래량"].rolling(20).sum()
        delta = d["종가"].diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
        d["RSI14"] = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
        d.loc[loss == 0, "RSI14"] = 100.0
        d = d.tail(days)
        for day, r in d.iterrows():
            rows.append({"ETF": name, "날짜": day.strftime("%Y-%m-%d"),
                         "시가": round(r["시가"], 0), "고가": round(r["고가"], 0), "저가": round(r["저가"], 0),
                         "종가": round(r["종가"], 0), "거래량": int(r["거래량"]),
                         "MA20": None if pd.isna(r["MA20"]) else round(r["MA20"], 1),
                         "VWAP20": None if pd.isna(r["VWAP20"]) else round(r["VWAP20"], 1),
                         "RSI14": None if pd.isna(r["RSI14"]) else round(r["RSI14"], 1)})
    return pd.DataFrame(rows)


def build(px, bench, flows=None, fund=None, short=None, etf=None):
    sr = sector_returns(px)
    si = sector_index(sr)
    res = {"rot_rrg": rrg(si, bench), "rot_corr": co_movement(sr),
           "rot_breadth": breadth(px), "rot_events": event_study(sr, bench),
           "rot_stocks": stock_table(px)}
    if flows:
        res["rot_flows"] = flows_summary(flows)
    if fund:
        res["rot_valuation"] = valuation_table(fund)
    if short:
        res["rot_short"] = short_table(short)
    if etf:
        res["etf_ohlcv"] = etf_indicators(etf)
    return res


def summarize(res):
    r = res["rot_rrg"]
    last = r[r["날짜"] == r["날짜"].max()].set_index("섹터")
    print("[RRG 최신]\n", last[["RS_Ratio", "RS_Momentum", "사분면"]], "\n")
    c = res["rot_corr"]
    print(f"[동조성] 최신 {c['동조성'].iloc[-1]:.2f} / 20일 전 {c['동조성'].iloc[-21]:.2f}\n" if len(c) > 21 else c.tail())
    b = res["rot_breadth"]
    print("[브레드스 최신]\n", b[b["날짜"] == b["날짜"].max()].set_index("섹터")["20일선위비율"], "\n")
    print("[이벤트 스터디]\n", res["rot_events"].pivot_table(index=["이벤트", "섹터"], columns="구간",
                                                             values="초과수익률(%)"))
    if "rot_flows" in res:
        print("\n[수급 20일, 억원]\n", res["rot_flows"].pivot(index="섹터", columns="주체", values="20일(억원)"))
    st = res["rot_stocks"]
    print("\n[후발 후보]\n", st[st["후발후보"] == "Y"][["섹터", "종목", "20일수익률(%)", "섹터평균대비(%p)"]])


if __name__ == "__main__":
    OUT = os.environ.get("OUT_DIR", ".")
    os.makedirs(OUT, exist_ok=True)
    status = {"run_at": dt.datetime.utcnow().isoformat() + "Z", "files": {}, "errors": {}}
    end = dt.date.today()
    s, e = (end - dt.timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d"), end.strftime("%Y%m%d")

    def step(name, fn):
        try:
            return fn()
        except Exception as ex:
            status["errors"][name] = f"{type(ex).__name__}: {ex}"
            traceback.print_exc()
            return None

    res = {}
    got = step("closes", lambda: fetch_closes(s, e))
    if got is None or not len(got[0]):
        status["errors"].setdefault("closes", "시세를 받지 못했습니다(빈 결과)")
    flows = step("flows", lambda: fetch_flows((end - dt.timedelta(days=60)).strftime("%Y%m%d"), e))
    fund = step("fundamentals", lambda: fetch_fundamentals((end - dt.timedelta(days=365 * VAL_YEARS)).strftime("%Y%m%d"), e))
    short = step("short", lambda: fetch_short((end - dt.timedelta(days=60)).strftime("%Y%m%d"), e))
    codes = step("etf_codes", lambda: resolve_etf_codes(ETF_NAMES, e)) or dict(ETF_CODES)
    etf = step("etf_ohlcv", lambda: fetch_etf_ohlcv((end - dt.timedelta(days=ETF_DAYS * 2 + 60)).strftime("%Y%m%d"), e, codes))
    if got is not None and len(got[0]) and len(got[0].columns):
        px, bench = got
        res.update(step("build", lambda: build(px, bench, flows, fund, short, etf)) or {})
        last_day = px.index[-1].strftime("%Y%m%d")
    else:
        if etf:
            res["etf_ohlcv"] = step("etf_indicators", lambda: etf_indicators(etf))
        last_day = e
    h = step("etf_holdings", lambda: fetch_etf_holdings(codes, last_day))
    if h is not None and len(h):
        res["etf_holdings"] = h
    for name, df in res.items():
        if df is None or not len(df):
            continue
        df.to_csv(os.path.join(OUT, f"{name}.csv"), index=False, encoding="utf-8")
        status["files"][name] = int(len(df))
    with open(os.path.join(OUT, "status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=1)
    print(json.dumps(status, ensure_ascii=False, indent=1))
    if "rot_rrg" in res:
        summarize(res)
