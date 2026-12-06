"""
資料集可用性測試
================
測試專案需要的資料集能不能抓、欄位長什麼樣子。

用法：
    1. pip install -r requirements.txt
    2. 把 env_example.txt 改名成 .env（注意前面有一個點、沒有 .txt），填入 TDX 的 Client ID / Secret
    3. python test_datasets.py              （預設測試下週六的時刻表）
       python test_datasets.py 2026-12-13   （指定日期）

執行完會：
    - 在畫面上印出每份資料的測試結果
    - 把原始資料存到 data/raw/
    - 把測試報告存成 data/test_report.txt（不含金鑰，可以直接分享）

TDX 呼叫次數：約 7 次（免費額度每月約 3,000 次）
為避免撞到「每分鐘 5 次」的限制，每次 TDX 呼叫之間會自動等 13 秒，全部跑完約 2 分鐘。
"""

import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv

try:  # Windows 終端機顯示中文
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

RAW_DIR = Path("data/raw")
RAW_DIR.mkdir(parents=True, exist_ok=True)
REPORT_PATH = Path("data/test_report.txt")
report_lines = []

TDX_TOKEN_URL = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
TDX_BASE = "https://tdx.transportdata.tw/api/basic"
CULTURE_URL = "https://cloud.culture.tw/frontsite/trans/SearchShowAction.do?method=doFindTypeJ&category={}"
TDX_WAIT_SECONDS = 13

results = []  # (名稱, 是否成功, 備註)


# ---------- 輸出工具 ----------
def log(msg=""):
    print(msg)
    report_lines.append(msg)


def header(title):
    log()
    log("=" * 60)
    log(title)
    log("=" * 60)


def save_raw(name, data):
    path = RAW_DIR / f"{name}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"  原始資料已存：{path}")


def as_list(data, *keys):
    """TDX v2 回傳 list，v3 回傳 dict 包一層；統一轉成 list。"""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in keys:
            if k in data and isinstance(data[k], list):
                return data[k]
    return []


def zh(name_obj):
    if isinstance(name_obj, dict):
        return name_obj.get("Zh_tw", "")
    return str(name_obj or "")


def norm(s):
    return (s or "").replace("台", "臺").strip()


# ---------- 文化部 ----------
def test_culture(category, label, days=14):
    header(f"[文化部] {label}（category={category}）")
    try:
        r = requests.get(CULTURE_URL.format(category), timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        log(f"  ❌ 失敗：{e}")
        results.append((f"文化部 {label}", False, str(e)[:80]))
        return
    save_raw(f"culture_cat{category}", data)

    start = datetime.now()
    end = start + timedelta(days=days)
    sessions = []
    for ev in data:
        for s in ev.get("showInfo") or []:
            try:
                t = datetime.strptime(s.get("time", ""), "%Y/%m/%d %H:%M:%S")
            except ValueError:
                continue
            if start <= t < end:
                sessions.append((ev, s, t))

    n = len(sessions)
    no_ll = sum(1 for _, s, _ in sessions if not s.get("latitude") or not s.get("longitude"))
    no_end = sum(1 for _, s, _ in sessions if not s.get("endTime"))
    fake_end = sum(1 for _, s, _ in sessions if (s.get("endTime") or "").endswith(("23:59:00", "23:00:00")))
    no_price = sum(1 for _, s, _ in sessions if not (s.get("price") or "").strip())

    log(f"  活動總數：{len(data)}")
    log(f"  未來 {days} 天場次：{n}")
    if n:
        log(f"    缺經緯度：{no_ll}（{no_ll / n:.0%}）")
        log(f"    缺結束時間：{no_end}（{no_end / n:.0%}）")
        log(f"    結束時間疑似預設值（23:00/23:59）：{fake_end}（{fake_end / n:.0%}）")
        log(f"    缺票價：{no_price}（{no_price / n:.0%}）")
        log("  範例 3 筆：")
        for ev, s, t in sorted(sessions, key=lambda x: x[2])[:3]:
            log(f"    - {ev.get('title')}")
            log(f"      {s.get('time')} ~ {s.get('endTime')}｜{s.get('locationName')}")
            log(f"      座標 ({s.get('latitude')}, {s.get('longitude')})｜票價：{s.get('price') or '（未提供）'}")
    results.append((f"文化部 {label}", True, f"未來{days}天 {n} 場"))


# ---------- TDX ----------
class TDX:
    def __init__(self, cid, secret):
        self.cid, self.secret = cid, secret
        self.token = None
        self.calls = 0
        self.last_call = 0.0

    def get_token(self):
        r = requests.post(
            TDX_TOKEN_URL,
            data={"grant_type": "client_credentials", "client_id": self.cid, "client_secret": self.secret},
            headers={"content-type": "application/x-www-form-urlencoded"},
            timeout=30,
        )
        r.raise_for_status()
        self.token = r.json()["access_token"]

    def get(self, path, params=None):
        wait = TDX_WAIT_SECONDS - (time.time() - self.last_call)
        if self.last_call and wait > 0:
            print(f"  （等待 {wait:.0f} 秒，避免超過每分鐘呼叫上限）")
            time.sleep(wait)
        p = {"$format": "JSON"}
        p.update(params or {})
        r = requests.get(
            TDX_BASE + path,
            params=p,
            headers={"authorization": f"Bearer {self.token}", "Accept-Encoding": "gzip"},
            timeout=60,
        )
        self.last_call = time.time()
        self.calls += 1
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}：{r.text[:200]}")
        return r.json()


def run_tdx_test(name, fn):
    try:
        note = fn()
        results.append((name, True, note or ""))
    except Exception as e:
        log(f"  ❌ 失敗：{e}")
        results.append((name, False, str(e)[:80]))


def find_station(stations, name):
    target = norm(name)
    for s in stations:
        if norm(zh(s.get("StationName"))) == target:
            return s
    return None


def show_fields(rec):
    log(f"  欄位：{list(rec.keys())}")
    log("  第 1 筆：")
    log("    " + json.dumps(rec, ensure_ascii=False)[:400])


def main():
    load_dotenv()
    test_date = sys.argv[1] if len(sys.argv) > 1 else None
    if not test_date:
        today = date.today()
        test_date = (today + timedelta(days=(5 - today.weekday()) % 7 or 7)).isoformat()  # 下週六

    log(f"資料集測試｜執行時間 {datetime.now():%Y-%m-%d %H:%M}｜時刻表測試日期 {test_date}")

    # 1. 文化部（免金鑰）
    test_culture(1, "音樂表演資訊")
    test_culture(17, "演唱會")

    # 2. TDX
    header("[TDX] 取得 Access Token")
    cid, secret = os.getenv("TDX_CLIENT_ID"), os.getenv("TDX_CLIENT_SECRET")
    if not cid or not secret:
        log("  ❌ 找不到 TDX_CLIENT_ID / TDX_CLIENT_SECRET，請確認 .env 檔")
        results.append(("TDX Token", False, ".env 未設定"))
        return finish(None)
    tdx = TDX(cid, secret)
    try:
        tdx.get_token()
        log("  ✅ 取得 Token 成功")
        results.append(("TDX Token", True, ""))
    except Exception as e:
        log(f"  ❌ 失敗：{e}")
        results.append(("TDX Token", False, str(e)[:80]))
        return finish(tdx)

    cache = {}

    # 2-1 高鐵車站
    def thsr_station():
        header("[TDX] 高鐵車站")
        data = tdx.get("/v2/Rail/THSR/Station")
        save_raw("thsr_station", data)
        st = as_list(data, "Stations")
        cache["thsr"] = st
        log(f"  車站數：{len(st)}")
        show_fields(st[0])
        return f"{len(st)} 站"

    run_tdx_test("TDX 高鐵車站", thsr_station)

    # 2-2 高鐵時刻表（臺北 → 新竹）
    def thsr_od():
        header(f"[TDX] 高鐵每日時刻表：臺北 → 新竹（{test_date}）")
        o = find_station(cache.get("thsr", []), "臺北")
        d = find_station(cache.get("thsr", []), "新竹")
        if not o or not d:
            raise RuntimeError("在車站資料中找不到臺北或新竹站")
        data = tdx.get(f"/v2/Rail/THSR/DailyTimetable/OD/{o['StationID']}/to/{d['StationID']}/{test_date}")
        save_raw("thsr_od_taipei_hsinchu", data)
        trains = as_list(data, "TrainTimetables")
        log(f"  當日班次：{len(trains)}")
        if trains:
            show_fields(trains[0])
            deps = sorted(t.get("OriginStopTime", {}).get("DepartureTime", "") for t in trains)
            log(f"  最後 3 班發車時間：{deps[-3:]}")
        return f"{len(trains)} 班"

    run_tdx_test("TDX 高鐵時刻表", thsr_od)

    # 2-3 臺鐵車站
    def tra_station():
        header("[TDX] 臺鐵車站")
        data = tdx.get("/v3/Rail/TRA/Station")
        save_raw("tra_station", data)
        st = as_list(data, "Stations")
        cache["tra"] = st
        log(f"  車站數：{len(st)}")
        show_fields(st[0])
        return f"{len(st)} 站"

    run_tdx_test("TDX 臺鐵車站", tra_station)

    # 2-4 臺鐵時刻表（臺北 → 新竹）
    def tra_od():
        header(f"[TDX] 臺鐵每日時刻表：臺北 → 新竹（{test_date}）")
        o = find_station(cache.get("tra", []), "臺北")
        d = find_station(cache.get("tra", []), "新竹")
        if not o or not d:
            raise RuntimeError("在車站資料中找不到臺北或新竹站")
        data = tdx.get(f"/v3/Rail/TRA/DailyTrainTimetable/OD/{o['StationID']}/to/{d['StationID']}/{test_date}")
        save_raw("tra_od_taipei_hsinchu", data)
        trains = as_list(data, "TrainTimetables")
        log(f"  當日班次：{len(trains)}")
        if trains:
            log(f"  第 1 筆欄位：{list(trains[0].keys())}")
            deps = []
            for t in trains:
                stops = t.get("StopTimes") or []
                if stops:
                    deps.append(stops[0].get("DepartureTime", ""))
            deps.sort()
            log(f"  最後 3 班發車時間：{deps[-3:]}")
            log("  第 1 筆：")
            log("    " + json.dumps(trains[0], ensure_ascii=False)[:400])
        return f"{len(trains)} 班"

    run_tdx_test("TDX 臺鐵時刻表", tra_od)

    # 2-5 臺北捷運車站
    def metro_station():
        header("[TDX] 臺北捷運車站")
        data = tdx.get("/v2/Rail/Metro/Station/TRTC")
        save_raw("trtc_station", data)
        st = as_list(data, "Stations")
        log(f"  車站數：{len(st)}")
        show_fields(st[0])
        return f"{len(st)} 站"

    run_tdx_test("TDX 臺北捷運車站", metro_station)

    # 2-6 臺北捷運首末班車
    def metro_lastrain():
        header("[TDX] 臺北捷運首末班車")
        data = tdx.get("/v2/Rail/Metro/FirstLastTimetable/TRTC")
        save_raw("trtc_first_last", data)
        rows = as_list(data, "FirstLastTimetables")
        log(f"  筆數：{len(rows)}")
        show_fields(rows[0])
        return f"{len(rows)} 筆"

    run_tdx_test("TDX 臺北捷運首末班車", metro_lastrain)

    finish(tdx)


def finish(tdx):
    header("測試結果總覽")
    for name, ok, note in results:
        log(f"  {'✅' if ok else '❌'} {name:<20} {note}")
    if tdx:
        log(f"\n  本次 TDX 資料呼叫：{tdx.calls} 次（另加 1 次取 Token）")
    REPORT_PATH.write_text("\n".join(report_lines), encoding="utf-8")
    print(f"\n測試報告已存：{REPORT_PATH}（不含金鑰，可直接分享）")


if __name__ == "__main__":
    main()
