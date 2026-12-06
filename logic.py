"""
logic.py — 散場後趕不趕得上車
==============================
核心判斷邏輯。這裡只做計算，不碰網路，所以可以單獨測試。

計算流程（一場演出 × 一個回家車站）：
    1. 散場時間 + 離場緩衝（人潮）              → 離開場館的時間
    2. 找場館附近的高鐵站、臺鐵站（候選出發站）
    3. 算場館 → 各出發站要多久：步行、捷運、或計程車估計，取最快的
    4. 離開場館時間 + 交通時間 + 進站緩衝        → 最早可以上車的時間
    5. 時刻表中，發車時間 ≥ 最早上車時間的班次都算「趕得上」
    6. 依「到家時間」排序，選出最佳方案；同時算出「最晚幾點要離開場館」

所有假設參數集中在 DEFAULTS，報告的「假設與限制」可以直接引用。
"""

import heapq
import math
from collections import defaultdict
from datetime import datetime, timedelta

DEFAULTS = {
    "walk_m_per_min": 75,       # 步行速度：每分鐘 75 公尺（約 4.5 km/h）
    "detour": 1.3,              # 繞路係數：實際路線 ≈ 直線距離 × 1.3
    "max_walk_m": 1500,         # 單段步行上限（公尺）
    "exit_buffer_min": 10,      # 散場後離開場館的時間（人潮）
    "station_buffer_min": {"THSR": 10, "TRA": 5},  # 進站、找月台的時間
    "metro_wait_min": 4,        # 捷運平均候車時間
    "metro_transfer_min": 5,    # 捷運轉乘步行時間
    "taxi_kmh": 25,             # 計程車／公車平均速度
    "taxi_wait_min": 8,         # 叫車或等公車時間
    "allow_taxi": True,         # 走路和捷運都不行時，是否用計程車估計
    "rail_radius_km": 15,       # 只考慮場館方圓幾公里內的車站
    "rail_k": 3,                # 每種鐵路最多考慮幾個候選出發站
    "tra_station_classes": ("0", "1"),  # 臺鐵只考慮特等、一等站（自強號會停）
    "min_slack_min": 5,         # 餘裕少於幾分鐘算「很趕」，不當首選
}

SYSTEM_ZH = {"THSR": "高鐵", "TRA": "臺鐵"}


# ------------------------------------------------------------------
# 小工具
# ------------------------------------------------------------------
def norm(name):
    return (name or "").replace("台", "臺").strip()


def zh(name_obj):
    return name_obj.get("Zh_tw", "") if isinstance(name_obj, dict) else str(name_obj or "")


def station_pos(st):
    p = st.get("StationPosition") or {}
    lat, lon = p.get("PositionLat"), p.get("PositionLon")
    return (lat, lon) if lat and lon else (None, None)


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def find_station(stations, name):
    target = norm(name)
    for s in stations:
        if norm(zh(s.get("StationName"))) == target:
            return s
    return None


def _st(name):
    return name if name.endswith("站") else name + "站"


def hm(dt):
    return dt.strftime("%H:%M") if dt else "--:--"


# ------------------------------------------------------------------
# 時刻表正規化
# ------------------------------------------------------------------
def _at(date_str, hhmm, after=None):
    """把 'HH:MM' 轉成 datetime。凌晨 0~3 點的發車視為隔天；早於 after 的到達時間也視為隔天。"""
    dt = datetime.strptime(f"{date_str} {hhmm}", "%Y-%m-%d %H:%M")
    if after is None and dt.hour < 4:
        dt += timedelta(days=1)
    if after is not None and dt < after:
        dt += timedelta(days=1)
    return dt


def normalize_thsr(raw, date_str):
    trains = []
    for t in raw if isinstance(raw, list) else raw.get("TrainTimetables", []):
        o, d = t.get("OriginStopTime") or {}, t.get("DestinationStopTime") or {}
        if not o.get("DepartureTime") or not d.get("ArrivalTime"):
            continue
        dep = _at(date_str, o["DepartureTime"])
        arr = _at(date_str, d["ArrivalTime"], after=dep)
        trains.append({
            "system": "THSR",
            "train_no": (t.get("DailyTrainInfo") or {}).get("TrainNo", ""),
            "train_type": "",
            "dep": dep,
            "arr": arr,
            "warnings": [],
        })
    return sorted(trains, key=lambda x: x["dep"])


def normalize_tra(raw, origin_id, dest_id, date_str):
    """
    臺鐵 OD 查詢的 StopTimes 只有出發站和到達站兩筆。
    排除觀光列車（ServiceType=4，環島之星等不單售車票），並標示不賣站票的班次。
    """
    trains = []
    for t in raw.get("TrainTimetables", []) if isinstance(raw, dict) else raw:
        info = t.get("TrainInfo") or {}
        note = info.get("Note") or ""
        if info.get("ServiceType") == 4 or "不單售車票" in note:
            continue
        if info.get("SuspendedFlag"):
            continue
        stops = t.get("StopTimes") or []
        o = next((s for s in stops if s.get("StationID") == origin_id), None)
        d = next((s for s in stops if s.get("StationID") == dest_id), None)
        if not o or not d or o.get("SuspendedFlag") or d.get("SuspendedFlag"):
            continue
        dep = _at(date_str, o["DepartureTime"])
        arr = _at(date_str, d["ArrivalTime"], after=dep)
        if (arr - dep) > timedelta(hours=8):  # 繞一大圈的班次（例如環島），不合理就排除
            continue
        warnings = []
        if "不發售無座票" in note:
            warnings.append("不賣站票，建議先訂位")
        trains.append({
            "system": "TRA",
            "train_no": info.get("TrainNo", ""),
            "train_type": zh(info.get("TrainTypeName")).split("(")[0],
            "dep": dep,
            "arr": arr,
            "warnings": warnings,
        })
    return sorted(trains, key=lambda x: x["dep"])


# ------------------------------------------------------------------
# 捷運路網（最短時間）
# ------------------------------------------------------------------
class MetroGraph:
    """用「捷運站間行駛時間」建路網，同名不同線的車站視為轉乘站，用 Dijkstra 算最短時間。"""

    def __init__(self, stations, s2s, params=None):
        p = {**DEFAULTS, **(params or {})}
        self.wait = p["metro_wait_min"]
        self.nodes = {}
        for st in stations:
            lat, lon = station_pos(st)
            if lat:
                self.nodes[st["StationID"]] = (zh(st.get("StationName")), lat, lon)
        self.adj = defaultdict(dict)
        for route in s2s:
            for tt in route.get("TravelTimes") or []:
                a, b = tt.get("FromStationID"), tt.get("ToStationID")
                sec = (tt.get("RunTime") or 0) + (tt.get("StopTime") or 0)
                if a and b and sec > 0:
                    m = sec / 60
                    for x, y in ((a, b), (b, a)):
                        if m < self.adj[x].get(y, 1e9):
                            self.adj[x][y] = m
        by_name = defaultdict(list)
        for sid, (name, _, _) in self.nodes.items():
            by_name[norm(name)].append(sid)
        for ids in by_name.values():
            for a in ids:
                for b in ids:
                    if a != b:
                        self.adj[a][b] = min(self.adj[a].get(b, 1e9), p["metro_transfer_min"])
        self.ok = len(self.adj) > 0

    def nearest(self, lat, lon):
        best = None
        for sid, (_, slat, slon) in self.nodes.items():
            d = haversine_m(lat, lon, slat, slon)
            if best is None or d < best[1]:
                best = (sid, d)
        return best

    def name(self, sid):
        return self.nodes.get(sid, (sid,))[0]

    def group(self, sid):
        """同名車站（不同線的代碼）視為同一站，例如中正紀念堂 G10 與 R08。"""
        name = norm(self.name(sid))
        return [k for k, v in self.nodes.items() if norm(v[0]) == name] or [sid]

    def travel_min(self, a, b):
        """回傳 (分鐘數（含候車）, 經過站名清單)；到不了回傳 (None, [])。起訖站的所有同名代碼都可以當起點／終點。"""
        sources, targets = set(self.group(a)), set(self.group(b))
        if sources & targets:
            return 0.0, [self.name(a)]
        dist, prev = {x: 0.0 for x in sources}, {}
        pq = [(0.0, x) for x in sources]
        heapq.heapify(pq)
        reached = None
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist.get(u, 1e9):
                continue
            if u in targets:
                reached = u
                break
            for v, w in self.adj[u].items():
                nd = d + w
                if nd < dist.get(v, 1e9):
                    dist[v], prev[v] = nd, u
                    heapq.heappush(pq, (nd, v))
        if reached is None:
            return None, []
        path, cur = [reached], reached
        while cur not in sources:
            cur = prev[cur]
            path.append(cur)
        names = []
        for sid in reversed(path):
            n = self.name(sid)
            if not names or names[-1] != n:
                names.append(n)
        return dist[reached] + self.wait, names


# ------------------------------------------------------------------
# 場館 → 車站
# ------------------------------------------------------------------
def access_time(v_lat, v_lon, s_lat, s_lon, metro=None, params=None):
    """
    回傳 (分鐘, 方式, 說明)。
    方式：walk（步行）、metro（步行＋捷運＋步行）、taxi（計程車／公車估計）。
    步行和捷運都可行時取較快者；兩者都不行才用計程車估計。
    """
    p = {**DEFAULTS, **(params or {})}
    walk = p["walk_m_per_min"]
    det = p["detour"]
    direct_m = haversine_m(v_lat, v_lon, s_lat, s_lon) * det
    options = []
    if direct_m <= p["max_walk_m"]:
        options.append((direct_m / walk, "walk", f"步行約 {direct_m:.0f} 公尺"))
    if metro is not None and metro.ok:
        m1, d1 = metro.nearest(v_lat, v_lon)
        m2, d2 = metro.nearest(s_lat, s_lon)
        d1, d2 = d1 * det, d2 * det
        if m1 != m2 and d1 <= p["max_walk_m"] and d2 <= p["max_walk_m"]:
            t, path = metro.travel_min(m1, m2)
            if t is not None:
                total = (d1 + d2) / walk + t
                options.append((total, "metro",
                                f"步行 {d1:.0f} 公尺到捷運{_st(path[0])} → 搭到{_st(path[-1])}"
                                f"（{len(path) - 1} 站，約 {t:.0f} 分，含候車）→ 步行 {d2:.0f} 公尺"))
    if options:
        return min(options, key=lambda x: x[0])
    if p["allow_taxi"]:
        t = direct_m / 1000 / p["taxi_kmh"] * 60 + p["taxi_wait_min"]
        return t, "taxi", f"計程車／公車估計（約 {direct_m / 1000:.1f} 公里）"
    return None, "none", "步行與捷運都無法到達"


def candidate_stations(v_lat, v_lon, stations, system, home_station, params=None):
    p = {**DEFAULTS, **(params or {})}
    pool = stations
    if system == "TRA":
        major = [s for s in stations if str(s.get("StationClass")) in p["tra_station_classes"]]
        pool = major or stations
    out = []
    for s in pool:
        if home_station and s.get("StationID") == home_station.get("StationID"):
            continue
        lat, lon = station_pos(s)
        if not lat:
            continue
        d = haversine_m(v_lat, v_lon, lat, lon)
        if d <= p["rail_radius_km"] * 1000:
            out.append((d, s))
    out.sort(key=lambda x: x[0])
    return [s for _, s in out[: p["rail_k"]]]


# ------------------------------------------------------------------
# 主計算
# ------------------------------------------------------------------
def plan_trip(show_end, v_lat, v_lon, homes, stations, get_trains, metro=None, params=None):
    """
    show_end   : 散場時間（datetime）
    homes      : {"THSR": 高鐵車站 dict 或 None, "TRA": 臺鐵車站 dict 或 None}
    stations   : {"THSR": 高鐵車站清單, "TRA": 臺鐵車站清單}
    get_trains : 函式 (system, origin_id, dest_id, date_str) → 正規化後的班次清單
    回傳 dict：
        options  : 趕得上的所有方案（依到家時間排序）
        best     : 最早到家的方案（沒有則 None）
        latest_leave : 最晚離開場館的時間（以所有候選站的末班車回推）
        checked  : 檢查過的出發站與交通方式（說明計算依據用）
    """
    p = {**DEFAULTS, **(params or {})}
    leave = show_end + timedelta(minutes=p["exit_buffer_min"])
    date_str = show_end.strftime("%Y-%m-%d")
    options, checked = [], []
    latest_leave, latest_train = None, None

    for system in ("THSR", "TRA"):
        home = homes.get(system)
        if not home:
            continue
        for st in candidate_stations(v_lat, v_lon, stations[system], system, home, p):
            s_lat, s_lon = station_pos(st)
            acc_min, method, desc = access_time(v_lat, v_lon, s_lat, s_lon, metro, p)
            if acc_min is None:
                continue
            buf = p["station_buffer_min"][system]
            ready = leave + timedelta(minutes=acc_min + buf)
            trains = get_trains(system, st["StationID"], home["StationID"], date_str)
            checked.append({
                "system": system, "from": zh(st.get("StationName")), "access_min": acc_min,
                "method": method, "access_desc": desc, "ready": ready, "n_trains": len(trains),
            })
            for tr in trains:
                # 最晚離場時間 = 發車 − 進站緩衝 − 交通時間
                must_leave = tr["dep"] - timedelta(minutes=buf + acc_min)
                opt = {
                    **tr,
                    "from": zh(st.get("StationName")),
                    "to": zh(home.get("StationName")),
                    "access_min": acc_min,
                    "method": method,
                    "access_desc": desc,
                    "ready": ready,
                    "slack_min": (tr["dep"] - ready).total_seconds() / 60,
                    "must_leave": must_leave,
                }
                if latest_leave is None or must_leave > latest_leave:
                    latest_leave, latest_train = must_leave, opt
                if tr["dep"] >= ready:
                    options.append(opt)

    # 同一班車可能從好幾個站都搭得到（例如高鐵南港、台北、板橋），只留餘裕最多的上車站
    by_train = {}
    for o in options:
        key = (o["system"], o["train_no"])
        if key not in by_train or o["slack_min"] > by_train[key]["slack_min"]:
            by_train[key] = o
    options = sorted(by_train.values(), key=lambda o: (o["arr"], -o["slack_min"]))
    for o in options:
        o["tight"] = o["slack_min"] < p["min_slack_min"]

    fastest = options[0] if options else None
    safe = [o for o in options if not o["tight"]]
    # 首選：餘裕足夠的班次中最早到家的；全部都很趕時才退而求其次
    best = safe[0] if safe else fastest
    # 趕不上時：要提早幾分鐘離場才搭得上末班車；趕得上時：最多還能多待幾分鐘
    margin = (latest_leave - leave).total_seconds() / 60 if latest_leave else None
    return {
        "leave": leave,
        "options": options,
        "best": best,
        "fastest": fastest,
        "latest_leave": latest_leave,
        "latest_train": latest_train,
        "margin_min": margin,
        "checked": checked,
    }


def describe_option(o):
    warns = list(o["warnings"]) + (["很趕，散場晚一點就搭不上"] if o.get("tight") else [])
    w = f"｜⚠️ {'、'.join(warns)}" if warns else ""
    kind = f"{SYSTEM_ZH[o['system']]} {o['train_type']}".strip()
    return (f"{kind} {o['train_no']} 次："
            f"{o['from']} {hm(o['dep'])} → {o['to']} {hm(o['arr'])}"
            f"（餘裕 {o['slack_min']:.0f} 分）{w}")
