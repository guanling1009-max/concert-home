"""
散場回家規劃 — Streamlit 介面
==============================
啟動：
    .venv\\Scripts\\python.exe -m streamlit run app.py

兩種模式：
    🎼 挑一場音樂會：從文化部的演出資料中，找出看完還回得了家的場次
    🎫 我已經買票了：自己選場館、輸入散場時間，規劃回家方式
"""

from datetime import date, datetime, time, timedelta

import pandas as pd
import streamlit as st

import data
import logic

st.set_page_config(page_title="散場回家規劃", page_icon="🎵", layout="wide")

# 大型演唱會場館（文化部資料沒有這些場次）。座標為約略值，使用者可自行修正。
PRESET_VENUES = {
    "臺北小巨蛋": (25.0514, 121.5497),
    "臺北大巨蛋": (25.0437, 121.5606),
    "臺北流行音樂中心": (25.0521, 121.5977),
    "高雄巨蛋": (22.6697, 120.3024),
    "高雄國家體育場（世運主場館）": (22.7021, 120.2947),
    "高雄流行音樂中心": (22.6205, 120.2858),
}

STATUS_COLOR = {"ok": "#1D9E75", "tight": "#EF9F27", "early": "#378ADD", "no": "#D85A30"}


# ------------------------------------------------------------------
# 資料載入（有快取）
# ------------------------------------------------------------------
@st.cache_resource(show_spinner="載入車站與捷運路網…（第一次執行需要從 TDX 下載，約 1 分鐘）")
def load_network():
    thsr = data.thsr_stations()
    tra = data.tra_stations()
    metro = logic.MetroGraph(data.metro_stations("TRTC"), data.metro_s2s_travel_time("TRTC"))
    return thsr, tra, metro


@st.cache_data(ttl=3600, show_spinner="載入文化部演出資料…")
def load_sessions():
    return data.load_sessions()


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_trains(system, origin_id, dest_id, date_str):
    """回傳 {"trains": 班次, "used": 實際使用的時刻表日期}。若用的是別天的時刻表，班次時間平移到查詢日期。"""
    raw, used = data.od_raw(system, origin_id, dest_id, date_str)
    if system == "THSR":
        trains = logic.normalize_thsr(raw, used)
    else:
        trains = logic.normalize_tra(raw, origin_id, dest_id, used)
    shift = datetime.strptime(date_str, "%Y-%m-%d") - datetime.strptime(used, "%Y-%m-%d")
    for t in trains:
        t["dep"] += shift
        t["arr"] += shift
    return {"trains": trains, "used": used}


WEEKDAY_ZH = "一二三四五六日"


def make_get_trains(errors, notes):
    def get_trains(system, o, d, ds):
        try:
            r = fetch_trains(system, o, d, ds)
        except Exception as e:
            errors.append(f"{logic.SYSTEM_ZH[system]} {o}→{d}（{ds}）時刻表下載失敗：{e}")
            return []
        if r["used"] != ds:
            wd = WEEKDAY_ZH[datetime.strptime(r["used"], "%Y-%m-%d").weekday()]
            notes.add(f"{logic.SYSTEM_ZH[system]} {ds} 的時刻表還沒公布，暫用 {r['used']}（同為星期{wd}）的時刻表估算，"
                      f"正式時刻表公布後結果可能不同。")
        return r["trains"]
    return get_trains


# ------------------------------------------------------------------
# 顯示用小工具
# ------------------------------------------------------------------
def train_label(o):
    kind = f"{logic.SYSTEM_ZH[o['system']]} {o['train_type']}".strip()
    return f"{kind} {o['train_no']} 次｜{o['from']} {logic.hm(o['dep'])} → {o['to']} {logic.hm(o['arr'])}"


def status_of(res):
    if res["best"]:
        return ("tight", "⚠️ 很趕") if res["best"].get("tight") else ("ok", "✅ 可行")
    m = res["margin_min"]
    if m is not None and -m <= 30:
        return "early", f"🏃 提早 {-m:.0f} 分離場"
    return "no", "❌ 趕不上"


def render_plan(res, params):
    best, fastest = res["best"], res["fastest"]
    if best:
        st.success(f"**推薦**：{train_label(best)}　（上車前餘裕 {best['slack_min']:.0f} 分）")
        st.caption(f"怎麼去：{best['access_desc']}")
        if fastest is not best:
            st.warning(f"**最快但很趕**：{train_label(fastest)}　（餘裕只有 {fastest['slack_min']:.0f} 分，散場晚一點就搭不上）")
        m = res["margin_min"]
        if m is not None and m < 60 and res["latest_train"]:
            st.info(f"🎶 想多待一下（例如聽安可）？最晚 **{logic.hm(res['latest_leave'])}** 要離開場館，"
                    f"可搭當天最後一班：{train_label(res['latest_train'])}")
    else:
        lt = res["latest_train"]
        if lt:
            st.error(f"散場後已沒有趕得上的車。若提早 **{-res['margin_min']:.0f} 分鐘**、"
                     f"在 **{logic.hm(res['latest_leave'])}** 前離開場館，可搭：{train_label(lt)}")
            st.caption(f"怎麼去：{lt['access_desc']}")
        else:
            st.error("這一天沒有可搭的車次。")

    warns = sorted({w for o in res["options"][:5] for w in o["warnings"]})
    if warns:
        st.caption("⚠️ " + "；".join(warns))

    if res["options"]:
        rows = [{
            "班次": f"{logic.SYSTEM_ZH[o['system']]} {o['train_type']} {o['train_no']}".replace("  ", " "),
            "上車站": o["from"],
            "發車": logic.hm(o["dep"]),
            "到站": logic.hm(o["arr"]),
            "餘裕（分）": round(o["slack_min"]),
            "提醒": "、".join(o["warnings"] + (["很趕"] if o.get("tight") else [])),
        } for o in res["options"][:8]]
        with st.expander(f"其他可搭的班次（共 {len(res['options'])} 班，列出前 8 班）"):
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    with st.expander("計算依據"):
        st.markdown(f"- 散場後 {params['exit_buffer_min']} 分鐘離開場館 → **{logic.hm(res['leave'])}**")
        for c in res["checked"]:
            st.markdown(f"- {logic.SYSTEM_ZH[c['system']]}{c['from']}站：{c['access_desc']}，共 {c['access_min']:.0f} 分；"
                        f"加上進站 {params['station_buffer_min'][c['system']]} 分 → 最早 **{logic.hm(c['ready'])}** 上車"
                        f"（當日 {c['n_trains']} 班）")


# ------------------------------------------------------------------
# 介面
# ------------------------------------------------------------------
st.title("🎵 散場回家規劃")
st.caption("看完音樂會、演唱會，還趕得上回家的高鐵、臺鐵嗎？　資料來源：文化部藝文資料、交通部 TDX")

try:
    thsr, tra, metro = load_network()
except Exception as e:
    st.error(f"車站資料載入失敗：{e}\n\n請確認 .env 的 TDX 金鑰設定正確。")
    st.stop()

# ---- 側邊欄：回家設定 ----
thsr_sorted = sorted(thsr, key=lambda x: x["StationID"])          # 由北到南
tra_by_county = {}
for stn in sorted(tra, key=lambda x: x["StationID"]):             # 代碼大致依路線順序
    tra_by_county.setdefault(data.station_county(stn), []).append(stn)
counties = [c for c in data.COUNTY_ORDER if c in tra_by_county] + \
           sorted(c for c in tra_by_county if c not in data.COUNTY_ORDER)


def idx_of(items, name, default=0):
    for i, x in enumerate(items):
        if logic.norm(logic.zh(x.get("StationName"))) == logic.norm(name):
            return i
    return default


with st.sidebar:
    st.header("🏠 回家設定")

    use_thsr = st.checkbox("搭高鐵回家", value=True)
    home_thsr = None
    if use_thsr:
        home_thsr = st.selectbox(
            "高鐵下車站", thsr_sorted, index=idx_of(thsr_sorted, "新竹"),
            format_func=lambda x: f"{logic.zh(x.get('StationName'))}"
                                  f"（{x.get('LocationCity', '')}{x.get('LocationTown', '')}）")

    use_tra = st.checkbox("搭臺鐵回家", value=True)
    home_tra = None
    if use_tra:
        county = st.selectbox("縣市", counties, index=counties.index("新竹市") if "新竹市" in counties else 0)
        options = tra_by_county[county]
        home_tra = st.selectbox("臺鐵下車站", options, index=idx_of(options, "新竹"),
                                format_func=lambda x: logic.zh(x.get("StationName")))

    with st.expander("⚙️ 進階假設"):
        exit_buf = st.slider("散場後離開場館需要（分）", 0, 45, logic.DEFAULTS["exit_buffer_min"],
                             help="人潮多的大型場館建議調高")
        thsr_buf = st.slider("高鐵進站時間（分）", 0, 30, logic.DEFAULTS["station_buffer_min"]["THSR"])
        tra_buf = st.slider("臺鐵進站時間（分）", 0, 30, logic.DEFAULTS["station_buffer_min"]["TRA"])
        min_slack = st.slider("餘裕少於幾分鐘算「很趕」", 0, 20, logic.DEFAULTS["min_slack_min"])
        max_walk = st.slider("單段最多走幾公尺", 300, 3000, logic.DEFAULTS["max_walk_m"], step=100)
        allow_taxi = st.checkbox("走路、捷運都不行時，用計程車估算", value=True)

params = {
    **logic.DEFAULTS,
    "exit_buffer_min": exit_buf,
    "station_buffer_min": {"THSR": thsr_buf, "TRA": tra_buf},
    "min_slack_min": min_slack,
    "max_walk_m": max_walk,
    "allow_taxi": allow_taxi,
}
homes = {"THSR": home_thsr, "TRA": home_tra}
home_label = "／".join(f"{logic.SYSTEM_ZH[k]}{logic.zh(v.get('StationName'))}" for k, v in homes.items() if v)
if not any(homes.values()):
    st.warning("請在左側至少勾選一種回家方式。")
    st.stop()

today = date.today()
next_sat = today + timedelta(days=(5 - today.weekday()) % 7 or 7)
tab_a, tab_b = st.tabs(["🎼 挑一場音樂會", "🎫 我已經買票了"])

# ==================================================================
# 模式 A：挑場次
# ==================================================================
with tab_a:
    try:
        sessions = load_sessions()
    except Exception as e:
        sessions = []
        st.error(f"文化部演出資料載入失敗：{e}")
    cities_all = sorted({s["city"] for s in sessions if s["city"]})

    c1, c2, c3 = st.columns([1, 2, 1])
    q_date = c1.date_input("日期", value=next_sat, min_value=today, max_value=today + timedelta(days=60))
    q_cities = c2.multiselect("地區", cities_all, default=[c for c in ("臺北市", "新北市") if c in cities_all])
    q_budget = c3.number_input("預算上限（元，0＝不限）", min_value=0, max_value=20000, value=0, step=100)
    q_noprice = st.checkbox("包含沒有公布票價的場次（約九成場次沒有票價）", value=True)

    if st.button("🔍 查詢這天的場次", type="primary"):
        pool = [s for s in sessions if s["start"].date() == q_date and s["city"] in q_cities]
        skipped = [s for s in pool if not (s["lat"] and s["lon"])]
        pool = [s for s in pool if s["lat"] and s["lon"]]
        if q_budget:
            pool = [s for s in pool if (s["price_min"] is not None and s["price_min"] <= q_budget)
                    or (s["price_min"] is None and q_noprice)]
        elif not q_noprice:
            pool = [s for s in pool if s["price_min"] is not None]
        errors, notes, rows = [], set(), []
        get_trains = make_get_trains(errors, notes)
        bar = st.progress(0.0, text="計算中…（第一次查詢這個日期，需要從 TDX 下載時刻表，可能要 1～2 分鐘）")
        for i, s in enumerate(pool[:40]):
            res = logic.plan_trip(s["end"], s["lat"], s["lon"], homes, {"THSR": thsr, "TRA": tra},
                                  get_trains, metro, params)
            rows.append((s, res))
            bar.progress((i + 1) / max(len(pool[:40]), 1), text=f"計算中…{i + 1}/{len(pool[:40])}")
        bar.empty()
        st.session_state["res_a"] = {"rows": rows, "errors": errors, "notes": sorted(notes),
                                     "skipped": len(skipped), "date": q_date, "home": home_label,
                                     "params": params}

    out = st.session_state.get("res_a")
    if out:
        rows = out["rows"]
        for e in out["errors"]:
            st.warning(e)
        for n in out.get("notes", []):
            st.info("📅 " + n)
        if not rows:
            st.info("這天在選定地區沒有符合條件的場次，換個日期或地區試試。")
        else:
            stats = [status_of(r)[0] for _, r in rows]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("場次", len(rows))
            m2.metric("✅ 回得了家", stats.count("ok") + stats.count("tight"))
            m3.metric("🏃 提早離場就趕得上", stats.count("early"))
            m4.metric("❌ 趕不上", stats.count("no"))
            if out["skipped"]:
                st.caption(f"另有 {out['skipped']} 場缺少場館座標，暫不列入。")
            if any("不賣站票" in w for _, r in rows for o in r["options"][:3] for w in o["warnings"]):
                st.info("💺 部分推薦班次**不賣站票**（例如普悠瑪、太魯閣、部分 EMU3000），散場後才買可能買不到，建議先訂位。")

            order = {"ok": 0, "tight": 1, "early": 2, "no": 3}
            rows.sort(key=lambda x: (order[status_of(x[1])[0]], x[0]["end"]))
            table = []
            for s, r in rows:
                code, label = status_of(r)
                b = r["best"]
                table.append({
                    "狀態": label,
                    "演出": s["title"],
                    "場館": s["venue"],
                    "散場": logic.hm(s["end"]) + ("（估）" if s["end_estimated"] else ""),
                    "推薦班次": train_label(b) if b else "—",
                    "到家": logic.hm(b["arr"]) if b else "—",
                    # 距離末班車還很遠時（例如下午場），不顯示最晚離場時間
                    "最晚離場": logic.hm(r["latest_leave"])
                    if r["margin_min"] is not None and r["margin_min"] < 60 else "—",
                    "票價": "未公布" if s["price_min"] is None else ("免費" if s["price_min"] == 0 else f"{s['price_min']} 起"),
                })
            st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch")

            mdf = pd.DataFrame([{"lat": s["lat"], "lon": s["lon"], "color": STATUS_COLOR[status_of(r)[0]]}
                                for s, r in rows])
            st.map(mdf, latitude="lat", longitude="lon", color="color", size=120)
            st.caption("地圖顏色：綠＝可行、橘＝很趕、藍＝提早離場就趕得上、紅＝趕不上")

            st.subheader("各場詳細")
            for s, r in rows:
                _, label = status_of(r)
                with st.expander(f"{label}｜{s['title']}｜{s['venue']} {logic.hm(s['end'])} 散場"):
                    if s["end_estimated"]:
                        st.caption("ℹ️ 主辦單位未提供可信的結束時間，以開演後 2 小時估計。")
                    if s["url"]:
                        st.markdown(f"[購票／節目資訊]({s['url']})")
                    render_plan(r, out["params"])

# ==================================================================
# 模式 B：已經買票
# ==================================================================
with tab_b:
    st.markdown("適合**大型演唱會**：文化部資料沒有這類場次，請自己選場館、輸入預估散場時間。")
    src = st.radio("場館", ["大型演唱會場館", "從演出資料的場館選", "自己輸入座標"], horizontal=True)
    if src == "大型演唱會場館":
        vname = st.selectbox("選擇場館", list(PRESET_VENUES))
        plat, plon = PRESET_VENUES[vname]
        st.caption("座標為約略值，誤差可能數百公尺；如果知道更準確的座標，請改選「自己輸入座標」。")
    elif src == "從演出資料的場館選":
        try:
            vmap = {s["venue"]: (s["lat"], s["lon"]) for s in load_sessions() if s["lat"] and s["lon"]}
        except Exception:
            vmap = {}
        if not vmap:
            st.warning("目前沒有可用的場館資料。")
            st.stop()
        vname = st.selectbox("選擇場館", sorted(vmap))
        plat, plon = vmap[vname]
    else:
        cc1, cc2 = st.columns(2)
        plat = cc1.number_input("緯度", value=25.0478, format="%.6f")
        plon = cc2.number_input("經度", value=121.5170, format="%.6f")
        vname = "自訂場館"

    b1, b2 = st.columns(2)
    b_date = b1.date_input("演出日期", value=next_sat, min_value=today, max_value=today + timedelta(days=60), key="b_date")
    b_end = b2.time_input("預估散場時間", value=time(22, 0), step=300,
                          help="演唱會常有安可，建議抓晚一點")

    if st.button("🚆 規劃回家方式", type="primary"):
        errors, notes = [], set()
        end_dt = datetime.combine(b_date, b_end)
        with st.spinner("計算中…（第一次查詢這個日期，需要從 TDX 下載時刻表）"):
            res = logic.plan_trip(end_dt, plat, plon, homes, {"THSR": thsr, "TRA": tra},
                                  make_get_trains(errors, notes), metro, params)
        st.session_state["res_b"] = {"res": res, "errors": errors, "notes": sorted(notes), "venue": vname,
                                     "end": end_dt, "lat": plat, "lon": plon, "params": params,
                                     "home": home_label}

    out_b = st.session_state.get("res_b")
    if out_b:
        for e in out_b["errors"]:
            st.warning(e)
        for n in out_b.get("notes", []):
            st.info("📅 " + n)
        _, label = status_of(out_b["res"])
        st.subheader(f"{label}｜{out_b['venue']}，{out_b['end']:%m/%d %H:%M} 散場 → {out_b['home']}")
        render_plan(out_b["res"], out_b["params"])
        st.map(pd.DataFrame([{"lat": out_b["lat"], "lon": out_b["lon"]}]), latitude="lat", longitude="lon", size=150)

# ------------------------------------------------------------------
# 資料來源與限制
# ------------------------------------------------------------------
with st.expander("📖 資料來源、假設與限制"):
    st.markdown("""
**資料來源**
- 演出場次：文化部藝文資料開放平臺（音樂表演、演唱會），每日更新
- 高鐵、臺鐵每日時刻表與車站：交通部 TDX 運輸資料流通服務
- 臺北捷運車站與站間行駛時間：交通部 TDX

**主要假設**（可在左側「進階假設」調整）
- 步行速度每分鐘 75 公尺，實際路線以直線距離 × 1.3 估算
- 捷運平均候車 4 分鐘、轉乘 5 分鐘
- 走路與捷運都不可行時，以時速 25 公里加 8 分鐘等車估算計程車或公車
- 主辦單位沒有可信的結束時間時，以開演後 2 小時估計

**限制**
- 約九成音樂會沒有公布票價，預算篩選只對有票價的場次有效
- 使用表定時刻，不含誤點；散場人潮、安可時間只能以假設值處理
- 高鐵、臺鐵的每日時刻表只公布未來幾週；查詢更遠的日期時，以最近一個同星期幾的時刻表估算
- 步行時間未考慮坡度（例如北藝大在山上），可能低估
- 捷運路網只涵蓋臺北捷運；其他城市的場館以步行或計程車估算
- 未檢查捷運末班車（臺北捷運營運到午夜後，跨縣市回家時通常不是限制）
""")
