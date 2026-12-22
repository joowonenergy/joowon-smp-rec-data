"""
주원에너지 SMP·REC 자동 갱신 스크립트
- 매일 GitHub Actions가 이 스크립트를 실행해서 data/smp-rec.json을 자동 업데이트합니다.
- docs/index.html: 히어로 카드 페이지 (GitHub Pages)
- docs/trend.html: 최근 30일 추이 그래프 페이지 (GitHub Pages)

* 2026-07-30: API가 육지/제주 SMP를 동일한 값으로 잘못 제공하는 문제를 확인.
주원에너지 사업장은 전부 육지(경남 김해) 소재이므로, 육지 기준 SMP 단일값만
사용하도록 구조를 단순화함 (KPX 공식 사이트 대조 검증 완료, 육지 값 자체는 정확함).
* 2026-08-25: REC는 매주 화·목요일에만 고시되므로, REC 카드의 "전일대비" 증감 표시를
제거하고 정적 안내 문구로 대체. 카드 디자인을 아이콘+컬러 상단바 스타일로 리뉴얼.
* 2026-08-31: data.go.kr 응답 지연 대응 위해 타임아웃 15초 -> 30초, 재시도 로직(최대 3회) 추가.
* 2026-09-04: KPX 공식 사이트 대조 결과, data.go.kr REC API가 실제 체결일(예: 9/3 목)에도
"거래일 아님(totalCount=0)"으로 잘못 응답하고 며칠 뒤에야 데이터가 반영되는 지연 사례를 확인.
이를 보완하기 위해 REC는 '오늘' 하루만 조회하지 않고, 최근 화·목 개장일을 함께 재조회해서
data.go.kr에 뒤늦게 올라온 체결 데이터가 있으면 과거 기록도 자동으로 보정하도록 개선.
(같은 날 후속 조치) 과거 날짜까지 매번 3회 재시도하니 API가 느릴 때 실행이 6~8분 이상 걸려서,
과거 날짜는 1회만 시도하고 조회 범위도 10일 -> 4일로 줄여 실행 시간을 단축함.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests
import time

SERVICE_KEY = os.environ.get("DATA_GO_KR_KEY", "")
JSON_PATH = "data/smp-rec.json"
KEEP_DAYS = 90
REC_WEIGHT = 1.2  # 화면에 고정 표기되는 REC 가중치
REQUEST_TIMEOUT = 30  # 15초 -> 30초로 상향 (data.go.kr 응답 지연 대응)
MAX_RETRIES = 3  # 최초 시도 + 재시도 2회 = 총 3회
RETRY_DELAY_SEC = 5  # 재시도 간 대기 시간
REC_LOOKBACK_DAYS = 4  # REC 데이터 지연 반영 보완: 최근 며칠의 화·목 개장일을 함께 재조회 (범위를 넓게 잡지 않아도 매일 실행되며 자연히 따라잡힘)

SMP_URL = "https://apis.data.go.kr/B552115/SmpWithForecastDemand/getSmpWithForecastDemand"
REC_URL = "https://apis.data.go.kr/B552115/RecMarketInfo2/getRecMarketInfo2"

KST = timezone(timedelta(hours=9))


def today_kst_str():
    return datetime.now(KST).strftime("%Y%m%d")


def today_kst_dashed():
    return datetime.now(KST).strftime("%Y-%m-%d")


def fetch_smp(date_str):
    """육지 기준 SMP 단일값을 반환한다 (주원에너지 사업장이 전부 육지 소재이므로)."""
    params = {
        "serviceKey": SERVICE_KEY,
        "pageNo": 1,
        "numOfRows": 48,
        "dataType": "json",
        "date": date_str,
    }
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            res = requests.get(SMP_URL, params=params, timeout=REQUEST_TIMEOUT)
            res.raise_for_status()
            data = res.json()
            result_code = data["response"]["header"]["resultCode"]
            if result_code != "00":
                print(f"[SMP] API 오류: {data['response']['header']['resultMsg']}")
                return None
            items = data["response"]["body"]["items"]["item"]
            land_values = [float(i["smp"]) for i in items if i["areaName"] == "육지"]
            if not land_values:
                print("[SMP] 육지 데이터가 비어있음")
                return None
            smp = round(sum(land_values) / len(land_values), 2)
            return smp
        except Exception as e:
            print(f"[SMP] 요청 실패 ({attempt}/{MAX_RETRIES}): {e}")
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY_SEC)
    print("[SMP] 재시도 모두 실패")
    return None


def fetch_rec_single(date_str, max_retries=MAX_RETRIES):
    """지정한 날짜(YYYYMMDD)의 REC 체결 정보를 조회한다.
    체결이 없거나(비거래일) API 오류인 경우 None을 반환한다.
    max_retries: 과거 날짜(지연 반영 확인용)는 1회만 시도해 전체 실행 시간을 짧게 유지하고,
    오늘 날짜만 기존처럼 여러 번 재시도한다."""
    params = {
        "serviceKey": SERVICE_KEY,
        "pageNo": 1,
        "numOfRows": 30,
        "dataType": "json",
        "bzDd": date_str,
    }
    for attempt in range(1, max_retries + 1):
        try:
            res = requests.get(REC_URL, params=params, timeout=REQUEST_TIMEOUT)
            res.raise_for_status()
            data = res.json()
            result_code = data["response"]["header"]["resultCode"]
            if result_code != "00":
                print(f"[REC] {date_str} API 오류(비거래일일 수 있음): {data['response']['header']['resultMsg']}")
                return None
            body = data["response"]["body"]
            if int(body.get("totalCount", 0)) == 0:
                print(f"[REC] {date_str} 체결 데이터 없음 (비거래일이거나 아직 미반영)")
                return None
            items = body["items"]["item"]
            item = items[0] if isinstance(items, list) else items
            return float(item["clsPrc"])
        except Exception as e:
            print(f"[REC] {date_str} 요청 실패 ({attempt}/{max_retries}): {e}")
            if attempt < max_retries:
                time.sleep(RETRY_DELAY_SEC)
    print(f"[REC] {date_str} 재시도 모두 실패")
    return None


def collect_recent_rec(date_compact, lookback_days=REC_LOOKBACK_DAYS):
    """오늘부터 최근 lookback_days일 사이의 화·목(REC 개장일)을 모두 재조회해서
    {날짜(YYYY-MM-DD): 종가} 형태로 반환한다.

    data.go.kr REC API가 체결 당일에는 '거래 없음'으로 응답했다가 며칠 뒤에야
    실제 체결 데이터를 반영하는 지연 사례가 확인되어(2026-09-04), 오늘 하루만
    보는 대신 최근 개장일을 함께 훑어서 뒤늦게 올라온 값을 놓치지 않도록 한다."""
    base_date = datetime.strptime(date_compact, "%Y%m%d")
    found = {}
    for offset in range(lookback_days + 1):
        check_date = base_date - timedelta(days=offset)
        if check_date.weekday() not in (1, 3):  # 화(1) · 목(3)요일만 개장
            continue
        check_str = check_date.strftime("%Y%m%d")
        check_dashed = check_date.strftime("%Y-%m-%d")
        retries = MAX_RETRIES if offset == 0 else 1
        price = fetch_rec_single(check_str, max_retries=retries)
        if price is not None:
            found[check_dashed] = price
    return found


def load_existing_data():
    if not os.path.exists(JSON_PATH):
        return []
    with open(JSON_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_data(records):
    records.sort(key=lambda r: r["date"], reverse=True)
    records = records[:KEEP_DAYS]
    os.makedirs(os.path.dirname(JSON_PATH), exist_ok=True)
    with open(JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    return records


def get_smp(record):
    """신규 'smp' 필드와, 이전 스키마의 'smp_land' 필드 모두 호환 처리."""
    if record.get("smp") is not None:
        return record["smp"]
    return record.get("smp_land")


def generate_html(records):
    """시황 히어로 (docs/index.html) — 오늘의 SMP·최근 REC + 배경 30일 흐름선 + 2027 제도 변경 안내 (확정된 사실만)"""
    records_json = json.dumps(records[:30], ensure_ascii=False)

    html = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SMP·REC 현황</title>
<link rel="stylesheet" crossorigin href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.min.css" />
<style>
* { box-sizing: border-box; }
body { margin:0; font-family:'Pretendard',sans-serif; background:#F7F8FB; word-break:keep-all; }
.jw-hero { position:relative; overflow:hidden; background:#F7F8FB; }
.jw-mark { position:absolute; right:-8px; top:-14px; font-size:clamp(78px,13vw,150px); font-weight:800; color:#EAEEF7; line-height:1; letter-spacing:-0.02em; white-space:nowrap; }
.jw-bg { position:absolute; inset:0; z-index:1; pointer-events:none; }
.jw-bg svg { position:absolute; inset:0; width:100%; height:100%; }
.jw-dot { position:absolute; width:13px; height:13px; border-radius:50%; background:#fff; box-sizing:border-box; margin:-6px 0 0 -6px; display:none; }
.jw-flow { animation:jwFlow 4s linear infinite; }
@keyframes jwFlow { to { stroke-dashoffset:-28; } }
@media (prefers-reduced-motion:reduce){ .jw-flow { animation:none; } }
.jw-in { position:relative; z-index:2; max-width:1120px; margin:0 auto; padding:48px 24px 28px; }
.jw-top { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px; }
.jw-eyebrow { font-size:15px; font-weight:800; color:#0F6E56; letter-spacing:0.04em; }
.jw-date { font-size:14px; color:#6B7280; }
.jw-title { font-size:clamp(28px,4vw,38px); font-weight:800; color:#132E80; margin:0 0 22px; line-height:1.3; }
.jw-cards { display:grid; grid-template-columns:repeat(2,1fr); gap:16px; margin-bottom:18px; }
.jw-card { background:#fff; border:1px solid #E1E6F2; border-radius:18px; padding:22px 26px; }
.jw-label { font-size:15px; font-weight:600; color:#6B7280; margin-bottom:4px; }
.jw-value { font-size:clamp(34px,5vw,52px); font-weight:800; line-height:1.1; }
.jw-smp { color:#132E80; } .jw-rec { color:#D85A30; }
.jw-unit { font-size:15px; font-weight:400; color:#6B7280; }
.jw-chip { display:inline-block; background:#F1F3F9; color:#4B5563; font-size:13px; padding:4px 12px; border-radius:999px; margin-top:10px; font-weight:600; }
.jw-chip.up { background:#FBEAE2; color:#B94A1F; } .jw-chip.down { background:#E3ECFB; color:#1A56C4; }
.jw-foot { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; }
.jw-rib { background:#EAF8F1; color:#0B4F3C; border:1px solid #BFE8D3; font-size:14px; font-weight:700; padding:9px 16px; border-radius:999px; text-decoration:none; }
.jw-more { font-size:14px; font-weight:700; color:#132E80; text-decoration:none; }
.jw-leg { font-size:12.5px; color:#6B7280; margin-top:12px; }
.jw-leg i { display:inline-block; vertical-align:middle; margin-right:4px; }
@media (max-width:640px){
.jw-in { padding:30px 16px 20px; }
.jw-eyebrow { font-size:13px; } .jw-date { font-size:12px; }
.jw-title { font-size:22px; margin-bottom:14px; }
.jw-cards { gap:10px; margin-bottom:14px; }
.jw-card { padding:14px 12px 16px; border-radius:14px; }
.jw-label { font-size:12.5px; }
.jw-value { font-size:27px; }
.jw-unit { font-size:12px; display:block; }
.jw-chip { font-size:11.5px; padding:3px 9px; margin-top:8px; }
.jw-rib { font-size:12.5px; padding:8px 12px; border-radius:12px; }
.jw-more { font-size:13px; }
}
</style>
</head>
<body>
<div class="jw-hero">
<div class="jw-bg" aria-hidden="true">
<div class="jw-mark">SMP·REC</div>
<svg viewBox="0 0 640 300" preserveAspectRatio="none">
<defs><clipPath id="jwClip"><rect id="jwClipRect" x="0" y="0" width="640" height="300"/></clipPath></defs>
<line x1="0" x2="640" y1="75" y2="75" stroke="#E8ECF5" vector-effect="non-scaling-stroke"/>
<line x1="0" x2="640" y1="150" y2="150" stroke="#E8ECF5" vector-effect="non-scaling-stroke"/>
<line x1="0" x2="640" y1="225" y2="225" stroke="#E8ECF5" vector-effect="non-scaling-stroke"/>
<g clip-path="url(#jwClip)">
<polyline id="jwLineS" fill="none" stroke="rgba(19,46,128,0.16)" stroke-width="3" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
<polyline id="jwLineR" class="jw-flow" fill="none" stroke="rgba(216,90,48,0.35)" stroke-width="2.4" stroke-dasharray="8 6" vector-effect="non-scaling-stroke"/>
</g>
</svg>
<span class="jw-dot" id="jwDot1" style="border:3px solid #132E80"></span>
<span class="jw-dot" id="jwDot2" style="border:3px solid #D85A30"></span>
</div>
<div class="jw-in">
<div class="jw-top"><span class="jw-eyebrow">SMP · REC 시황</span><span class="jw-date" id="jwDateLabel">- 기준</span></div>
<h2 class="jw-title">오늘의 SMP · 최근 REC 거래가격</h2>
<div class="jw-cards">
<div class="jw-card">
<div class="jw-label">SMP 계통한계가격</div>
<div class="jw-value jw-smp"><span id="jwSmpValue">-</span><span class="jw-unit"> 원/kWh</span></div>
<span id="jwSmpDelta" class="jw-chip"></span>
</div>
<div class="jw-card">
<div class="jw-label">REC 공급인증서</div>
<div class="jw-value jw-rec"><span id="jwRecValue">-</span><span class="jw-unit"> 원/REC</span></div>
<span class="jw-chip">직전 거래일 가격</span>
</div>
</div>
<div class="jw-foot">
<a class="jw-rib" id="jwRib" href="https://joowonenergy.co.kr/smp-rec#jw-which" target="_top">2027년 태양광 전력 판매 방식이 달라져요 →</a>
<a class="jw-more" href="https://joowonenergy.co.kr/smp-rec#jw-trend" target="_top">30일 추이 자세히 보기 ↓</a>
</div>
<div class="jw-leg"><i style="width:14px;height:3px;background:rgba(19,46,128,.35);border-radius:2px"></i>SMP 30일 흐름 <i style="width:14px;height:0;border-top:3px dotted rgba(216,90,48,.6);margin-left:10px"></i>REC 30일 흐름 · 배경선은 흐름만 보여 주는 참고용이에요</div>
</div>
</div>
<script>
var jwData = REPLACE_WITH_JSON;
function jwGetSmp(r) { if (r.smp !== undefined && r.smp !== null) return Number(r.smp) || 0; return Number(r.smp_land) || 0; }
var jwSeries = jwData.slice().reverse();
var jwS = jwSeries.map(jwGetSmp), jwR = jwSeries.map(function (r) { return Number(r.rec) || 0; });
var jwN = jwS.length;
function jwFmt(v, d) { return v.toFixed(d).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
function jwRange(a) { var lo = Math.min.apply(null, a), hi = Math.max.apply(null, a); if (hi === lo) hi = lo + 1; return [lo, hi]; }
var jwRs = jwRange(jwS), jwRr = jwRange(jwR);
function jwYs(v) { return 215 - (v - jwRs[0]) / (jwRs[1] - jwRs[0]) * 165; }
function jwYr(v) { return 235 - (v - jwRr[0]) / (jwRr[1] - jwRr[0]) * 190; }
function jwPts(a, f) { return a.map(function (v, i) { return (i / Math.max(jwN - 1, 1) * 640).toFixed(1) + ',' + f(v).toFixed(1); }).join(' '); }
function jwLerp(a, t) { var x = t * (jwN - 1), i = Math.min(Math.floor(x), jwN - 2), f = x - i; return a[i] + (a[i + 1] - a[i]) * f; }
var jwToday = jwData[0], jwYest = jwData[1] || jwData[0];
var jwSmpT = jwGetSmp(jwToday), jwRecT = Number(jwToday.rec) || 0;
function jwFinal() {
document.getElementById('jwSmpValue').textContent = jwSmpT.toFixed(2);
document.getElementById('jwRecValue').textContent = jwRecT.toLocaleString();
document.getElementById('jwClipRect').setAttribute('width', 640);
document.getElementById('jwDot1').style.display = document.getElementById('jwDot2').style.display = 'none';
document.getElementById('jwRib').style.opacity = 1;
}
(function () {
var d = jwSmpT - jwGetSmp(jwYest), el = document.getElementById('jwSmpDelta');
if (Math.abs(d) < 0.005) { el.className = 'jw-chip'; el.textContent = '전일 대비 변동 없음'; }
else { el.className = 'jw-chip ' + (d > 0 ? 'up' : 'down'); el.textContent = (d > 0 ? '▲ ' : '▼ ') + Math.abs(d).toFixed(2) + ' (전일 대비)'; }
document.getElementById('jwDateLabel').textContent = jwToday.date + ' 기준';
document.getElementById('jwLineS').setAttribute('points', jwPts(jwS, jwYs));
document.getElementById('jwLineR').setAttribute('points', jwPts(jwR, jwYr));
jwFinal();
var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
if (reduce || jwN < 3) return;
var rib = document.getElementById('jwRib'), d1 = document.getElementById('jwDot1'), d2 = document.getElementById('jwDot2'), cr = document.getElementById('jwClipRect');
rib.style.opacity = 0; cr.setAttribute('width', 0);
var s0 = null;
function step(ts) {
if (s0 === null) s0 = ts;
var t = Math.min((ts - s0) / 2000, 1), e = 1 - Math.pow(1 - t, 3);
cr.setAttribute('width', 640 * e);
if (t < 1) {
var sv = jwLerp(jwS, e), rv = jwLerp(jwR, e);
d1.style.display = d2.style.display = 'block';
d1.style.left = d2.style.left = (e * 100) + '%';
d1.style.top = (jwYs(sv) / 300 * 100) + '%'; d2.style.top = (jwYr(rv) / 300 * 100) + '%';
document.getElementById('jwSmpValue').textContent = sv.toFixed(2);
document.getElementById('jwRecValue').textContent = jwFmt(Math.round(rv), 0);
if (t >= 0.9) rib.style.opacity = Math.min(1, (t - 0.9) * 10);
requestAnimationFrame(step);
} else { jwFinal(); }
}
requestAnimationFrame(step);
})();
</script>
</body>
</html>"""

    html = html.replace("REPLACE_WITH_JSON", records_json)
    os.makedirs("docs", exist_ok=True)
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(html)
    print("docs/index.html 생성 완료")


def generate_trend_html(records):
    """최근 30일 추이 그래프 페이지 (docs/trend.html) — 꺾은선/막대 전환 + 전일 대비 툴팁"""
    trend = list(reversed(records[:30]))
    dates = [r["date"] for r in trend]
    labels = [r["date"][5:] for r in trend]
    smp = [get_smp(r) for r in trend]
    rec = [r["rec"] for r in trend]

    html = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SMP·REC 추이</title>
<link rel="stylesheet" crossorigin href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.min.css" />
<style>
body { margin:0; font-family:'Pretendard',sans-serif; background:#FBFCFE; word-break:keep-all; }
.jw-trend-wrap { padding:56px 40px; }
.jw-trend-head { text-align:center; max-width:720px; margin:0 auto 32px; }
.jw-accent-bar { width:48px; height:5px; background:#34B686; border-radius:3px; margin:0 auto 20px; }
.jw-trend-eyebrow { font-size:20px; color:#0F6E56; font-weight:800; margin-bottom:14px; }
.jw-trend-title { font-size:clamp(32px,5vw,44px); font-weight:800; color:#132E80; margin:0; }
.jw-trend-sub { font-size:15px; color:#6B7280; margin-top:10px; }
.jw-trend-card { max-width:1000px; margin:0 auto; background:#fff; border:1px solid #D1D5DB; border-radius:20px; box-shadow:0 12px 32px rgba(19,46,128,0.12); padding:28px 32px 32px; }
.jw-bar { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; margin-bottom:14px; }
.jw-legend { display:flex; flex-wrap:wrap; gap:16px; font-size:14px; font-weight:700; color:#374151; }
.jw-legend span { display:flex; align-items:center; gap:6px; }
.jw-dot-blue { width:10px; height:10px; border-radius:2px; background:#132E80; }
.jw-dot-coral { width:10px; height:10px; border-radius:2px; background:#D85A30; }
.jw-tabs { display:flex; background:#EEF1F8; border-radius:10px; padding:3px; }
.jw-tab { border:0; background:transparent; font:inherit; font-size:14px; font-weight:700; color:#4B5563; padding:7px 16px; border-radius:8px; cursor:pointer; }
.jw-tab[aria-pressed="true"] { background:#132E80; color:#fff; }
.jw-chart-box { position:relative; height:340px; }
.jw-hint { font-size:13px; color:#6B7280; margin-top:12px; text-align:center; }
@media (max-width:640px){
.jw-trend-wrap { padding:28px 16px 32px; }
.jw-trend-head { margin-bottom:20px; }
.jw-accent-bar { width:36px; height:4px; margin-bottom:14px; }
.jw-trend-eyebrow { font-size:13px; margin-bottom:8px; }
.jw-trend-title { font-size:24px; }
.jw-trend-sub { font-size:13px; }
.jw-trend-card { padding:14px 12px 18px; border-radius:16px; box-shadow:0 8px 22px rgba(19,46,128,0.10); }
.jw-legend { font-size:12px; gap:6px 12px; }
.jw-tab { font-size:13px; padding:6px 12px; }
.jw-chart-box { height:270px; }
}
</style>
</head>
<body>
<div class="jw-trend-wrap">
<div class="jw-trend-head">
<div class="jw-accent-bar"></div>
<div class="jw-trend-eyebrow">데이터로 보는 흐름</div>
<h2 class="jw-trend-title">최근 30일 SMP·REC 추이</h2>
<div class="jw-trend-sub">그래프에 마우스를 올리거나 누르면 그날 가격과 전일 대비를 볼 수 있어요</div>
</div>
<div class="jw-trend-card">
<div class="jw-bar">
<div class="jw-legend" id="jwLegend"></div>
<div class="jw-tabs" role="group" aria-label="그래프 형태 선택">
<button class="jw-tab" id="jwTabLine" type="button" aria-pressed="true">꺾은선</button>
<button class="jw-tab" id="jwTabBar" type="button" aria-pressed="false">막대</button>
</div>
</div>
<div class="jw-chart-box">
<canvas id="jwTrendChart" role="img" aria-label="최근 30일 SMP, REC 추이 차트">최근 30일 SMP와 REC 데이터 추이를 보여주는 차트입니다.</canvas>
</div>
<div class="jw-hint" id="jwHint"></div>
</div>
</div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>
<script>
var dates = REPLACE_DATES;
var labels = REPLACE_LABELS;
var smp = REPLACE_SMP;
var rec = REPLACE_REC;
var DOW = ['일','월','화','수','목','금','토'];
var jwMobile = window.matchMedia('(max-width:640px)').matches;
var flowOffset = 0, jwMode = 'line', jwChart = null, jwRaf = null;

function fmt(n, d) { return n.toFixed(d).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
function diffText(cur, prev, d) {
  var x = cur - prev;
  if (Math.abs(x) < 0.005) return '변동 없음';
  return (x > 0 ? '▲ ' : '▼ ') + fmt(Math.abs(x), d);
}
function tipLines(i) {
  var w = new Date(dates[i] + 'T00:00:00').getDay();
  var lines = [];
  var s = 'SMP  ' + smp[i].toFixed(2) + ' 원/kWh';
  if (i > 0) s += '   ' + diffText(smp[i], smp[i-1], 2) + ' (전일 대비)';
  lines.push(s);
  var r = 'REC  ' + rec[i].toLocaleString() + ' 원/REC';
  if (w === 2 || w === 4) { if (i > 0) r += '   ' + diffText(rec[i], rec[i-1], 0) + ' (전 거래일 대비)'; }
  else { r += '   (직전 거래일 가격)'; }
  lines.push(r);
  return lines;
}
function tipTitle(i) {
  var w = new Date(dates[i] + 'T00:00:00').getDay();
  return dates[i].slice(5).replace('-', '/') + ' (' + DOW[w] + ')';
}
var guidePlugin = {
  id: 'jwGuide',
  afterDatasetsDraw: function(chart) {
    if (jwMode !== 'line') return;
    var a = chart.tooltip && chart.tooltip.getActiveElements ? chart.tooltip.getActiveElements() : [];
    if (!a.length) return;
    var x = a[0].element.x, ca = chart.chartArea, c = chart.ctx;
    c.save(); c.setLineDash([]); c.lineWidth = 1; c.strokeStyle = '#9AA3B8';
    c.beginPath(); c.moveTo(x, ca.top); c.lineTo(x, ca.bottom); c.stroke(); c.restore();
  }
};
var flowPlugin = {
  id: 'jwFlow',
  beforeDatasetsDraw: function(chart) { chart.ctx.save(); chart.ctx.lineDashOffset = -flowOffset; },
  afterDatasetsDraw: function(chart) { chart.ctx.restore(); }
};
function tickFont() { return { size: jwMobile ? 10 : 12 }; }
function build(mode) {
  jwMode = mode;
  if (jwChart) { jwChart.destroy(); jwChart = null; }
  if (jwRaf) { cancelAnimationFrame(jwRaf); jwRaf = null; }
  var isLine = mode === 'line';
  var last = smp.length - 1;
  var datasets = [];
  if (isLine) {
    datasets.push({ label:'SMP', data: smp, borderColor:'#132E80', backgroundColor:'rgba(19,46,128,0.08)', borderWidth:2.5, pointRadius:0, pointHoverRadius:5, pointHoverBackgroundColor:'#132E80', yAxisID:'y' });
    datasets.push({ label:'REC', data: rec, borderColor:'#D85A30', borderWidth:2, borderDash:[6,4], pointRadius:0, pointHoverRadius:5, pointHoverBackgroundColor:'#D85A30', yAxisID:'y1' });
  } else {
    var colors = smp.map(function(v, i) { return i === last ? '#132E80' : '#C9D3EE'; });
    datasets.push({ label:'SMP', data: smp, type:'bar', backgroundColor: colors, hoverBackgroundColor:'#34B686', borderRadius:3, yAxisID:'y' });
  }
  var scales = {
    x:{ ticks:{ maxTicksLimit: jwMobile ? 4 : 8, maxRotation: jwMobile ? 0 : 50, minRotation: 0, font: tickFont(), color:'#6B7280' }, grid:{ display:false } },
    y:{ position:'left', beginAtZero: !isLine, title:{display:!jwMobile,text:'원/kWh',color:'#6B7280'}, ticks:{ font: tickFont(), color:'#6B7280' }, grid:{color:'#F1F1F1'} }
  };
  if (isLine) {
    scales.y1 = { position:'right', title:{display:!jwMobile,text:'원/REC',color:'#6B7280'}, ticks:{ font: tickFont(), color:'#6B7280', callback: function(v){ return jwMobile ? (v/1000).toFixed(1)+'k' : v.toLocaleString(); } }, grid:{display:false} };
  }
  jwChart = new Chart(document.getElementById('jwTrendChart'), {
    type: isLine ? 'line' : 'bar',
    data: { labels: labels, datasets: datasets },
    options: {
      responsive:true, maintainAspectRatio:false, animation:false,
      interaction:{ mode:'index', intersect:false },
      plugins:{
        legend:{ display:false },
        tooltip:{
          filter: function(item) { return item.datasetIndex === 0; },
          displayColors:false, backgroundColor:'#FFFFFF', borderColor:'#CFD6EA', borderWidth:1,
          titleColor:'#132E80', bodyColor:'#374151', padding:12, cornerRadius:10,
          titleFont:{ size: jwMobile ? 13 : 14, weight:'700' }, bodyFont:{ size: jwMobile ? 12 : 13 }, bodySpacing:4,
          callbacks:{
            title: function(items) { return tipTitle(items[0].dataIndex); },
            label: function(item) { return tipLines(item.dataIndex); }
          }
        }
      },
      scales: scales
    },
    plugins: isLine ? [flowPlugin, guidePlugin] : []
  });
  document.getElementById('jwLegend').innerHTML = isLine
    ? '<span><span class="jw-dot-blue"></span>SMP</span><span><span class="jw-dot-coral"></span>REC (우측 축)</span>'
    : '<span><span class="jw-dot-blue"></span>SMP (막대)</span>';
  document.getElementById('jwHint').textContent = isLine
    ? 'REC는 화·목요일에만 거래돼서, 거래가 없는 날은 직전 거래일 가격으로 이어 그렸어요.'
    : '막대는 SMP예요. REC 가격은 막대에 마우스를 올리거나 누르면 보여요.';
  document.getElementById('jwTabLine').setAttribute('aria-pressed', isLine ? 'true' : 'false');
  document.getElementById('jwTabBar').setAttribute('aria-pressed', isLine ? 'false' : 'true');
  if (isLine) { (function loop(){ flowOffset = (flowOffset+0.4)%10; if (jwChart) jwChart.draw(); jwRaf = requestAnimationFrame(loop); })(); }
}
document.getElementById('jwTabLine').addEventListener('click', function(){ build('line'); });
document.getElementById('jwTabBar').addEventListener('click', function(){ build('bar'); });
build('line');
</script>
</body>
</html>"""

    html = html.replace("REPLACE_DATES", json.dumps(dates))
    html = html.replace("REPLACE_LABELS", json.dumps(labels, ensure_ascii=False))
    html = html.replace("REPLACE_SMP", json.dumps(smp))
    html = html.replace("REPLACE_REC", json.dumps(rec))

    os.makedirs("docs", exist_ok=True)
    with open("docs/trend.html", "w", encoding="utf-8") as f:
        f.write(html)
    print("docs/trend.html 생성 완료")


def main():
    if not SERVICE_KEY:
        print("ERROR: DATA_GO_KR_KEY 환경변수(시크릿)가 설정되지 않았습니다.")
        sys.exit(1)

    date_compact = today_kst_str()
    date_dashed = today_kst_dashed()

    print(f"=== {date_dashed} 데이터 수집 시작 ===")

    smp = fetch_smp(date_compact)

    # REC: 오늘 하루만 보지 않고 최근 화·목 개장일을 함께 재조회 (지연 반영 보완)
    rec_recent = collect_recent_rec(date_compact)

    records = load_existing_data()
    records_by_date = {r["date"]: dict(r) for r in records}

    # 뒤늦게 반영된 체결가가 있으면 과거 기록도 보정
    for d, price in rec_recent.items():
        prev = records_by_date.get(d, {}).get("rec")
        if prev != price:
            if d in records_by_date:
                print(f"[REC] {d} 체결가 보정: {prev} → {price}")
            records_by_date[d] = {**records_by_date.get(d, {"date": d}), "rec": price}

    if smp is None:
        if records_by_date.get(date_dashed) is not None:
            print("SMP 조회 실패 → 오늘자 기존 값 유지")
            smp = get_smp(records_by_date[date_dashed])
        elif records:
            print("SMP 조회 실패 → 직전 값 유지")
            smp = get_smp(sorted(records, key=lambda r: r["date"], reverse=True)[0])
        else:
            print("SMP 조회 실패 & 기존 데이터도 없음 → 종료")
            sys.exit(1)

    if date_dashed in rec_recent:
        rec_price = rec_recent[date_dashed]
    else:
        prior_dates = sorted([d for d in records_by_date if d != date_dashed], reverse=True)
        if prior_dates:
            print("REC 비거래일 → 직전 거래가 유지")
            rec_price = records_by_date[prior_dates[0]].get("rec", 0)
        elif date_dashed in records_by_date:
            rec_price = records_by_date[date_dashed].get("rec", 0)
        else:
            print("REC 데이터 없음 & 기존 데이터도 없음 → 0으로 처리")
            rec_price = 0

    records_by_date[date_dashed] = {"date": date_dashed, "smp": smp, "rec": rec_price}

    records = save_data(list(records_by_date.values()))
    generate_html(records)
    generate_trend_html(records)

    print(f"저장 완료: {records_by_date[date_dashed]}")


if __name__ == "__main__":
    main()
