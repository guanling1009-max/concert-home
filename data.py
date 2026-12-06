"""
data.py — 資料下載與快取
========================
負責從文化部、TDX 抓資料，並存成本地快取檔（data/cache/），避免重複呼叫浪費額度。

快取規則：
    - 車站、捷運站間行駛時間：30 天更新一次（幾乎不會變）
    - 高鐵／臺鐵每日時刻表：每個日期一份，24 小時更新一次
    - 文化部演出資料：24 小時更新一次
    - 下載失敗時，若有舊快取就先用舊的（demo 時網路不穩也能用）

之後做 Streamlit 時，這裡的函式可以直接 import 使用。
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "data" / "cache"

TDX_TOKEN_URL = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
TDX_BASE = "https://tdx.transportdata.tw/api/basic"
CULTURE_URL = "https://cloud.culture.tw/frontsite/trans/SearchShowAction.do?method=doFindTypeJ&category={}"

TDX_MIN_INTERVAL = 12.5  # 秒；一般會員每把金鑰每分鐘約 5 次
STATION_MAX_AGE_H = 24 * 30
TIMETABLE_MAX_AGE_H = 24
CULTURE_MAX_AGE_H = 24


def _log(msg):
    try:
        print(msg)
    except UnicodeEncodeError:
        sys.stdout.buffer.write((msg + "\n").encode("utf-8", "replace"))


# ------------------------------------------------------------------
# 快取
# ------------------------------------------------------------------
def cached_json(name, max_age_hours, fetch):
    """有新鮮的快取就讀快取；沒有就呼叫 fetch() 下載並存檔。下載失敗時退回舊快取。"""
    path = CACHE_DIR / f"{name}.json"
    if path.exists():
        age_h = (time.time() - path.stat().st_mtime) / 3600
        if max_age_hours is None or age_h < max_age_hours:
            return json.loads(path.read_text(encoding="utf-8"))
    try:
        data = fetch()
    except Exception as e:
        if path.exists():
            _log(f"  ⚠️ {name} 下載失敗（{e}），改用舊快取")
            return json.loads(path.read_text(encoding="utf-8"))
        raise
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def as_list(data, *keys):
    """TDX v2 回傳 list，v3 回傳外面包一層的 dict；統一轉成 list。"""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                return data[k]
    return []


# ------------------------------------------------------------------
# TDX
# ------------------------------------------------------------------
class TDXClient:
    def __init__(self, verbose=True):
        load_dotenv(BASE_DIR / ".env")
        self.cid = os.getenv("TDX_CLIENT_ID")
        self.secret = os.getenv("TDX_CLIENT_SECRET")
        if not self.cid or not self.secret:  # 部署到 Streamlit Community Cloud 時改從 secrets 讀
            try:
                import streamlit as st
                self.cid = self.cid or st.secrets.get("TDX_CLIENT_ID")
                self.secret = self.secret or st.secrets.get("TDX_CLIENT_SECRET")
            except Exception:
                pass
        self.verbose = verbose
        self._token = None
        self._token_exp = 0.0
        self._last_call = 0.0
        self.live_calls = 0

    def _ensure_token(self):
        if self._token and time.time() < self._token_exp - 60:
            return
        if not self.cid or not self.secret:
            raise RuntimeError("找不到 TDX_CLIENT_ID / TDX_CLIENT_SECRET，請確認 .env 檔")
        r = requests.post(
            TDX_TOKEN_URL,
            data={"grant_type": "client_credentials", "client_id": self.cid, "client_secret": self.secret},
            headers={"content-type": "application/x-www-form-urlencoded"},
            timeout=30,
        )
        r.raise_for_status()
        j = r.json()
        self._token = j["access_token"]
        self._token_exp = time.time() + float(j.get("expires_in", 3600))

    def get(self, path, params=None):
        self._ensure_token()
        for attempt in range(2):
            wait = TDX_MIN_INTERVAL - (time.time() - self._last_call)
            if self._last_call and wait > 0:
                if self.verbose:
                    _log(f"  （等待 {wait:.0f} 秒，避免超過每分鐘呼叫上限）")
                time.sleep(wait)
            p = {"$format": "JSON"}
            p.update(params or {})
            if self.verbose:
                _log(f"  ↓ TDX {path}")
            r = requests.get(
                TDX_BASE + path,
                params=p,
                headers={"authorization": f"Bearer {self._token}", "Accept-Encoding": "gzip"},
                timeout=60,
            )
            self._last_call = time.time()
            self.live_calls += 1
            if r.status_code == 429 and attempt == 0:
                _log("  ⚠️ 超過呼叫頻率上限，等 60 秒後重試")
                time.sleep(60)
                continue
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}：{r.text[:200]}")
            return r.json()
        raise RuntimeError("TDX 呼叫失敗")


_client = None


def tdx():
    global _client
    if _client is None:
        _client = TDXClient()
    return _client


# ---- 車站 ----
def thsr_stations():
    return as_list(cached_json("thsr_station", STATION_MAX_AGE_H,
                               lambda: tdx().get("/v2/Rail/THSR/Station")), "Stations")


def tra_stations():
    return as_list(cached_json("tra_station", STATION_MAX_AGE_H,
                               lambda: tdx().get("/v3/Rail/TRA/Station")), "Stations")


def metro_stations(operator="TRTC"):
    return as_list(cached_json(f"metro_station_{operator}", STATION_MAX_AGE_H,
                               lambda: tdx().get(f"/v2/Rail/Metro/Station/{operator}")), "Stations")


def metro_s2s_travel_time(operator="TRTC"):
    """捷運站間行駛時間（相鄰兩站的行駛秒數＋停站秒數）"""
    return as_list(cached_json(f"metro_s2s_{operator}", STATION_MAX_AGE_H,
                               lambda: tdx().get(f"/v2/Rail/Metro/S2STravelTime/{operator}")),
                   "S2STravelTimes")


# ---- 每日時刻表（起訖站查詢） ----
def thsr_od_raw(origin_id, dest_id, date_str):
    return cached_json(
        f"thsr_od_{origin_id}_{dest_id}_{date_str}", TIMETABLE_MAX_AGE_H,
        lambda: tdx().get(f"/v2/Rail/THSR/DailyTimetable/OD/{origin_id}/to/{dest_id}/{date_str}"))


def tra_od_raw(origin_id, dest_id, date_str):
    return cached_json(
        f"tra_od_{origin_id}_{dest_id}_{date_str}", TIMETABLE_MAX_AGE_H,
        lambda: tdx().get(f"/v3/Rail/TRA/DailyTrainTimetable/OD/{origin_id}/to/{dest_id}/{date_str}"))


# ---- 時刻表供應日期 ----
# 高鐵、臺鐵的「每日時刻表」只提供未來幾週；查詢更遠的日期會回 HTTP 400「超過供應日期」。
# 這時改用「最近一個同星期幾、而且已公布」的時刻表估算。
TRAIN_DATES_PATH = {
    "THSR": "/v2/Rail/THSR/DailyTimetable/TrainDates",
    "TRA": "/v3/Rail/TRA/DailyTrainTimetable/TrainDates",
}


def _parse_supply_dates(raw):
    dates = set()

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("StartDate"), str) and isinstance(x.get("EndDate"), str):
                try:
                    d0 = datetime.strptime(x["StartDate"][:10], "%Y-%m-%d")
                    d1 = datetime.strptime(x["EndDate"][:10], "%Y-%m-%d")
                    while d0 <= d1 and len(dates) < 400:
                        dates.add(d0.strftime("%Y-%m-%d"))
                        d0 += timedelta(days=1)
                except ValueError:
                    pass
            for k, v in x.items():
                if k == "TrainDate" and isinstance(v, str):
                    dates.add(v[:10])
                elif k == "TrainDates" and isinstance(v, list):
                    for i in v:
                        if isinstance(i, str):
                            dates.add(i[:10])
                        else:
                            walk(i)
                elif isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(x, list):
            for i in x:
                walk(i)

    walk(raw)
    return sorted(d for d in dates if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d))


def supply_dates(system):
    """回傳已公布每日時刻表的日期清單；查不到時回傳空清單（之後改用試錯法）。"""
    try:
        raw = cached_json(f"train_dates_{system}", 12, lambda: tdx().get(TRAIN_DATES_PATH[system]))
    except Exception:
        return []
    return _parse_supply_dates(raw)


def pick_timetable_date(wanted, available):
    """wanted 已公布就用 wanted；否則用最近一個同星期幾的已公布日期。"""
    if not available or wanted in available:
        return wanted
    wd = datetime.strptime(wanted, "%Y-%m-%d").weekday()
    same = [d for d in available if datetime.strptime(d, "%Y-%m-%d").weekday() == wd] or available
    earlier = [d for d in same if d <= wanted]
    return earlier[-1] if earlier else same[0]


def od_raw(system, origin_id, dest_id, wanted):
    """抓起訖站時刻表，回傳 (原始資料, 實際使用的日期)。超過供應日期時自動往前找同星期幾的日期。"""
    fetch = thsr_od_raw if system == "THSR" else tra_od_raw
    use = pick_timetable_date(wanted, supply_dates(system))
    for _ in range(9):
        try:
            return fetch(origin_id, dest_id, use), use
        except RuntimeError as e:
            if "供應日期" not in str(e):
                raise
            use = (datetime.strptime(use, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    raise RuntimeError("找不到已公布的時刻表日期")


# ------------------------------------------------------------------
# 車站所在縣市
# ------------------------------------------------------------------
COUNTY_ORDER = ["基隆市", "臺北市", "新北市", "桃園市", "新竹市", "新竹縣", "苗栗縣", "臺中市", "彰化縣",
                "南投縣", "雲林縣", "嘉義市", "嘉義縣", "臺南市", "高雄市", "屏東縣", "宜蘭縣", "花蓮縣", "臺東縣"]


def station_county(st):
    """TDX 高鐵車站有 LocationCity；臺鐵車站沒有，從地址（前面可能有郵遞區號）取出縣市。"""
    city = (st.get("LocationCity") or "").replace("台", "臺")
    if city:
        return city
    addr = re.sub(r"^[\s\d]+", "", st.get("StationAddress") or "").replace("台", "臺")
    return addr[:3] if addr[:3].endswith(("市", "縣")) else "其他"


# ------------------------------------------------------------------
# 文化部演出資料
# ------------------------------------------------------------------
CULTURE_CATEGORIES = {"1": "音樂會", "17": "演唱會"}


def culture_events(category):
    def fetch():
        r = requests.get(CULTURE_URL.format(category), timeout=30)
        r.raise_for_status()
        return r.json()

    return cached_json(f"culture_cat{category}", CULTURE_MAX_AGE_H, fetch)


def _parse_dt(s):
    try:
        return datetime.strptime((s or "").strip(), "%Y/%m/%d %H:%M:%S")
    except ValueError:
        return None


def _to_float(x):
    try:
        v = float(x)
        return v if v != 0 else None
    except (TypeError, ValueError):
        return None


def parse_price(text):
    """從自由文字的票價欄位取出最低價。回傳 (最低價或 None, 原文)。"""
    text = (text or "").strip()
    if not text:
        return None, ""
    if "免費" in text or "自由入場" in text:
        return 0, text
    cleaned = re.sub(r"\d{2,4}[/.-]\d{1,2}[/.-]\d{1,2}", " ", text)  # 去掉日期
    cleaned = re.sub(r"\d{1,2}:\d{2}", " ", cleaned)                  # 去掉時間
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", cleaned)]
    nums = [n for n in nums if 50 <= n <= 100000]
    return (min(nums) if nums else None), text


def _is_fake_end(start, end):
    if end is None or end <= start:
        return True
    if end.strftime("%H:%M") in ("23:59", "23:00"):
        return True
    return (end - start) > timedelta(hours=5)


def load_sessions(categories=("1", "17"), default_duration_h=2.0):
    """
    把文化部資料整理成「一場次一筆」的清單。
    結束時間是假值（23:00、23:59、早於開演、超過 5 小時）時，改用「開演＋預設長度」並標記為估計值。
    """
    sessions = []
    for cat in categories:
        for ev in culture_events(cat):
            for s in ev.get("showInfo") or []:
                start = _parse_dt(s.get("time"))
                if not start:
                    continue
                end = _parse_dt(s.get("endTime"))
                end_estimated = _is_fake_end(start, end)
                if end_estimated:
                    end = start + timedelta(hours=default_duration_h)
                price_min, price_text = parse_price(s.get("price"))
                address = (s.get("location") or "").strip()
                sessions.append({
                    "category": CULTURE_CATEGORIES.get(cat, cat),
                    "title": (ev.get("title") or "").strip(),
                    "start": start,
                    "end": end,
                    "end_estimated": end_estimated,
                    "venue": (s.get("locationName") or "").strip(),
                    "address": address,
                    "city": address[:3].replace("台", "臺"),
                    "lat": _to_float(s.get("latitude")),
                    "lon": _to_float(s.get("longitude")),
                    "price_min": price_min,
                    "price_text": price_text,
                    "url": ev.get("webSales") or ev.get("sourceWebPromote") or "",
                })
    # 同一場（同名、同時間、同場地）可能重複出現，只留一筆，優先保留結束時間是真實值的
    unique = {}
    for x in sessions:
        key = (x["title"], x["start"], x["venue"])
        if key not in unique or (unique[key]["end_estimated"] and not x["end_estimated"]):
            unique[key] = x
    return sorted(unique.values(), key=lambda x: x["start"])
