"""
核心邏輯測試
============
用真實資料跑一次「散場後趕不趕得上車」，確認計算結果合理。

用法（在 concert_home 資料夾）：
    python test_logic.py                    預設：下週六、回家車站「新竹」
    python test_logic.py 2026-12-13         指定日期
    python test_logic.py 2026-12-13 臺中    指定日期和回家車站（高鐵、臺鐵同名站都會查）

會做的事：
    1. 下載並快取：高鐵／臺鐵／臺北捷運車站、捷運站間行駛時間（之後 30 天不會重抓）
    2. 抓文化部當天雙北的音樂會、演唱會
    3. 對每一場算出：最佳回家方案、最晚離場時間
    4. 結果存到 data/logic_report.txt（不含金鑰，可以直接分享）

TDX 呼叫：約 10～15 次，每次間隔 12.5 秒，全部約 3 分鐘。第二次執行同一天會直接讀快取，幾乎不花額度。
"""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import data
import logic

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPORT = Path(__file__).resolve().parent / "data" / "logic_report.txt"
lines = []


def log(msg=""):
    print(msg)
    lines.append(msg)


def header(t):
    log()
    log("=" * 64)
    log(t)
    log("=" * 64)


def main():
    if len(sys.argv) > 1:
        test_date = datetime.strptime(sys.argv[1], "%Y-%m-%d").date()
    else:
        today = date.today()
        test_date = today + timedelta(days=(5 - today.weekday()) % 7 or 7)
    home_name = sys.argv[2] if len(sys.argv) > 2 else "新竹"
    log(f"核心邏輯測試｜執行 {datetime.now():%Y-%m-%d %H:%M}｜日期 {test_date}｜回家車站 {home_name}")
    log(f"假設參數：{ {k: v for k, v in logic.DEFAULTS.items()} }")

    # ---- 1. 車站與捷運路網 ----
    header("1. 車站資料與捷運路網")
    thsr = data.thsr_stations()
    tra = data.tra_stations()
    mst = data.metro_stations("TRTC")
    s2s = data.metro_s2s_travel_time("TRTC")
    log(f"  高鐵 {len(thsr)} 站｜臺鐵 {len(tra)} 站｜臺北捷運 {len(mst)} 站｜站間行駛時間 {len(s2s)} 筆路線")
    if s2s:
        log("  站間行駛時間第 1 筆（確認格式用）：")
        log("    " + str(s2s[0])[:500])
    metro = logic.MetroGraph(mst, s2s)
    n_edges = sum(len(v) for v in metro.adj.values())
    log(f"  捷運路網：{len(metro.nodes)} 個節點、{n_edges} 條連線，{'✅ 可用' if metro.ok else '❌ 無法建立（會改用步行／計程車估計）'}")
    for a, b in [("中正紀念堂", "台北車站"), ("公館", "台北車站"), ("劍潭", "台北車站"), ("市政府", "台北車站"),
                 ("市政府", "南港"), ("淡水", "南港展覽館")]:
        ida = next((k for k, v in metro.nodes.items() if logic.norm(v[0]) == logic.norm(a)), None)
        idb = next((k for k, v in metro.nodes.items() if logic.norm(v[0]) == logic.norm(b)), None)
        if ida and idb:
            t, path = metro.travel_min(ida, idb)
            log(f"    {a} → {b}：{'到不了' if t is None else f'{t:.0f} 分（含候車 {metro.wait} 分）'}，經 {len(path)} 站")

    homes = {"THSR": logic.find_station(thsr, home_name), "TRA": logic.find_station(tra, home_name)}
    log(f"  回家車站：高鐵 {'✅' if homes['THSR'] else '❌ 無此站'}｜臺鐵 {'✅' if homes['TRA'] else '❌ 無此站'}")
    if not any(homes.values()):
        log("  ❌ 高鐵和臺鐵都找不到這個站名，請換一個站名")
        return finish()

    # ---- 2. 演出場次 ----
    header(f"2. {test_date} 雙北的演出場次")
    sessions = data.load_sessions()
    day = [s for s in sessions if s["start"].date() == test_date
           and s["city"] in ("臺北市", "新北市") and s["lat"] and s["lon"]]
    no_coord = [s for s in sessions if s["start"].date() == test_date
                and s["city"] in ("臺北市", "新北市") and not (s["lat"] and s["lon"])]
    log(f"  有座標的場次：{len(day)}｜缺座標（先跳過）：{len(no_coord)}")
    if not day:
        log("  這天雙北沒有場次，換個日期再試")
        return finish()

    # ---- 3. 逐場計算 ----
    header("3. 逐場計算回家方案")
    cache = {}

    def get_trains(system, o, d, ds):
        key = (system, o, d, ds)
        if key not in cache:
            try:
                if system == "THSR":
                    cache[key] = logic.normalize_thsr(data.thsr_od_raw(o, d, ds), ds)
                else:
                    cache[key] = logic.normalize_tra(data.tra_od_raw(o, d, ds), o, d, ds)
            except Exception as e:
                log(f"  ⚠️ {system} {o}→{d} 時刻表抓取失敗：{e}")
                cache[key] = []
        return cache[key]

    ok_count = 0
    for s in day[:25]:
        res = logic.plan_trip(s["end"], s["lat"], s["lon"], homes,
                              {"THSR": thsr, "TRA": tra}, get_trains, metro)
        est = "（估計）" if s["end_estimated"] else ""
        price = "未提供" if s["price_min"] is None else f"{s['price_min']} 元起"
        log()
        log(f"■ {s['title'][:40]}")
        log(f"  {s['venue']}｜散場 {logic.hm(s['end'])}{est}｜離場 {logic.hm(res['leave'])}｜票價 {price}")
        for c in res["checked"]:
            log(f"    · {logic.SYSTEM_ZH[c['system']]}{c['from']}站：{c['access_desc']}"
                f"（共 {c['access_min']:.0f} 分）→ 最早 {logic.hm(c['ready'])} 上車，當日 {c['n_trains']} 班")
        if res["best"]:
            ok_count += 1
            log(f"  ✅ 推薦：{logic.describe_option(res['best'])}")
            if res["fastest"] is not res["best"]:
                log(f"     最快（但很趕）：{logic.describe_option(res['fastest'])}")
            others = [o for o in res["options"] if o is not res["best"] and o is not res["fastest"]][:3]
            for o in others:
                log(f"     其他：{logic.describe_option(o)}")
        else:
            log("  ❌ 散場後已沒有趕得上的車")
        if res["latest_leave"]:
            log(f"  ⏰ 最晚 {logic.hm(res['latest_leave'])} 要離開場館（才趕得上當天最後一班）")

    header("總覽")
    log(f"  計算 {min(len(day), 25)} 場：趕得上 {ok_count} 場、趕不上 {min(len(day), 25) - ok_count} 場")
    log(f"  本次實際呼叫 TDX：{data.tdx().live_calls if data._client else 0} 次（其餘來自快取）")
    finish()


def finish():
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n報告已存：{REPORT}（不含金鑰，可直接分享）")


if __name__ == "__main__":
    main()
