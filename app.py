import streamlit as st
import pandas as pd
import plotly.express as px
import datetime, time, json, os, math, requests, base64, urllib.parse
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

st.set_page_config(layout="wide", page_title="Institutional Futures GEX Cockpit")
HOST = "api." + "schwabapi.com"
TOKEN_FILE = "schwab_token.json"

ny_now = datetime.datetime.now(ZoneInfo("America/New_York"))
t_mins = ny_now.hour * 60 + ny_now.minute
if ny_now.weekday() < 5 and 570 <= t_mins < 960:
    session_lbl = "🟢 RTH Open (9:30–16:00 ET)"
elif ny_now.weekday() < 5 and 240 <= t_mins < 570:
    session_lbl = "🟡 Pre-Market Session"
else:
    session_lbl = "🔵 Globex / Extended Hours"

col_title, col_refresh, col_clock = st.columns((3, 1, 1))
with col_title:
    st.title("⚡ Institutional Futures GEX Cockpit")
    st.caption(f"Live Dealer Hedging Walls • Gamma Flip • Expected Move • {session_lbl}")
with col_refresh:
    auto_refresh = st.checkbox("🔄 Auto-Refresh (2m)", value=False)
    if st.button("Refresh Now"):
        st.rerun()
with col_clock:
    st.metric(label="⏰ NY Market Time (EST)", value=ny_now.strftime("%H:%M:%S"), delta=ny_now.strftime("%a, %b %d"))

st.markdown("---")
st.sidebar.header("🔑 Schwab 7-Day Connection")
default_key = st.secrets.get("SCHWAB_APP_KEY", "") if hasattr(st, "secrets") else ""
default_sec = st.secrets.get("SCHWAB_APP_SECRET", "") if hasattr(st, "secrets") else ""
app_key = st.sidebar.text_input("App Key (Client ID)", value=default_key, type="password")
app_secret = st.sidebar.text_input("App Secret", value=default_sec, type="password")

st.sidebar.markdown("---")
st.sidebar.header("🎛️ Gamma Filter Settings")
exp_filter = st.sidebar.radio("Expiration Scope", ("All Expirations (Full Book)", "0DTE / Front Expiration Only"))
strike_win = st.sidebar.slider("Strike Window Around Spot", 12, 40, 24, step=4)

def save_tokens(token_data):
    token_data["saved_at"] = time.time()
    st.session_state["schwab_tokens"] = token_data
    with open(TOKEN_FILE, "w") as f:
        json.dump(token_data, f)

def get_valid_token(cid, csec):
    t_data = st.session_state.get("schwab_tokens")
    if not t_data and os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "r") as f:
            t_data = json.load(f)
            st.session_state["schwab_tokens"] = t_data
    if not t_data:
        return None
    if time.time() - t_data.get("saved_at", 0) > 1500:
        rtok = t_data.get("refresh_token")
        if not rtok:
            return None
        creds = base64.b64encode(f"{cid}:{csec}".encode()).decode()
        res = requests.post("https://" + HOST + "/v1/oauth/token", headers={"Authorization": f"Basic {creds}", "Content-Type": "application/x-www-form-urlencoded"}, data={"grant_type": "refresh_token", "refresh_token": rtok}, timeout=10)
        if res.status_code == 200:
            nd = res.json()
            if "refresh_token" not in nd:
                nd["refresh_token"] = rtok
            save_tokens(nd)
            return nd.get("access_token")
        return None
    return t_data.get("access_token")
token = None
if app_key and app_secret:
    token = get_valid_token(app_key.strip(), app_secret.strip())
    if token:
        st.sidebar.success("✅ Connected & Streaming Live!")
        if st.sidebar.button("Reset / Re-Login"):
            st.session_state.pop("schwab_tokens", None)
            if os.path.exists(TOKEN_FILE):
                os.remove(TOKEN_FILE)
            st.rerun()
    else:
        auth_url = "https://" + HOST + "/v1/oauth/authorize?client_id=" + app_key.strip() + "&redirect_uri=https://127.0.0.1"
        st.sidebar.markdown("**Step 1:** Copy login URL into a new tab:")
        st.sidebar.code(auth_url, language="text")
        r_in = st.sidebar.text_input("Step 2: Paste final 127.0.0.1 URL here:")
        if r_in and "code=" in r_in:
            code = next(iter(urllib.parse.parse_qs(urllib.parse.urlparse(r_in.strip()).query).get("code", ())), "")
            creds = base64.b64encode(f"{app_key.strip()}:{app_secret.strip()}".encode()).decode()
            res = requests.post("https://" + HOST + "/v1/oauth/token", headers={"Authorization": f"Basic {creds}", "Content-Type": "application/x-www-form-urlencoded"}, data={"grant_type": "authorization_code", "code": code, "redirect_uri": "https://127.0.0.1"}, timeout=10)
            if res.status_code == 200:
                save_tokens(res.json())
                st.rerun()
            else:
                st.sidebar.error(f"Auth Error ({res.status_code}): {res.text}")

def calculate_gamma_flip(df_sorted, fallback_spot):
    df_sorted = df_sorted.sort_values("Futures Level").reset_index(drop=True)
    df_sorted["CumGEX"] = df_sorted["Net GEX ($M)"].cumsum()
    for i in range(1, len(df_sorted)):
        prev_c, curr_c = df_sorted.loc[i - 1, "CumGEX"], df_sorted.loc[i, "CumGEX"]
        if (prev_c < 0 and curr_c >= 0) or (prev_c > 0 and curr_c <= 0):
            p_lvl, c_lvl = df_sorted.loc[i - 1, "Futures Level"], df_sorted.loc[i, "Futures Level"]
            return round(p_lvl + (abs(prev_c) / (abs(prev_c) + abs(curr_c))) * (c_lvl - p_lvl), 1)
    pos_strikes = df_sorted[df_sorted["Net GEX ($M)"] > 0]
    if not pos_strikes.empty:
        return round(float(pos_strikes.iloc[0]["Futures Level"]), 1)
    return round(fallback_spot, 1)


def fetch_gex(etf, fut_symbols, fallback, tok, zero_dte_only, s_count):
    res = requests.get("https://" + HOST + "/marketdata/v1/chains", headers={"Authorization": f"Bearer {tok}"}, params={"symbol": etf, "strikeCount": str(s_count), "strategy": "SINGLE"}, timeout=10)
    if res.status_code != 200:
        return None
    data = res.json()
    spot = float(data.get("underlyingPrice", 0))
    if spot == 0:
        return None
    fut_spot, ratio = spot * fallback, fallback
    try:
        qr = requests.get("https://" + HOST + "/marketdata/v1/quotes", headers={"Authorization": f"Bearer {tok}"}, params={"symbols": ",".join(fut_symbols)}, timeout=5)
        if qr.status_code == 200:
            q_json = qr.json()
            for sym in fut_symbols:
                lp = q_json.get(sym, {}).get("quote", {}).get("lastPrice") or q_json.get(sym, {}).get("quote", {}).get("mark")
                if lp and float(lp) > 0:
                    fut_spot, ratio = float(lp), float(lp) / spot
                    break
    except Exception:
        pass
    all_exps = sorted(list(set(list(data.get("callExpDateMap", {}).keys()) + list(data.get("putExpDateMap", {}).keys()))))
    target_exps = {all_exps[0]} if (zero_dte_only and all_exps) else set(all_exps)
    active_exp_label = all_exps[0].split(":")[0] if (zero_dte_only and all_exps) else f"All ({len(all_exps)} exps)"
    records, atm_ivs = [], []
    for m_key, mult in (("callExpDateMap", 1), ("putExpDateMap", -1)):
        for exp, strikes_map in data.get(m_key, {}).items():
            if exp not in target_exps:
                continue
            for k, clist in strikes_map.items():
                strike_f = float(k)
                for c in clist:
                    gex = float(c.get("gamma", 0)) * float(c.get("openInterest", 0)) * 100 * spot * 0.01 * mult
                    records.append({"ETF Strike": strike_f, "Futures Level": round(strike_f * ratio, 1), "Net GEX ($M)": gex / 1e6})
                    if abs(strike_f - spot) / spot < 0.006 and float(c.get("volatility", 0)) > 0:
                        atm_ivs.append(float(c.get("volatility", 0)) / 100.0)
    df = pd.DataFrame(records)
    if df.empty:
        return None
    grp = df.groupby(list(("ETF Strike", "Futures Level")), as_index=False).sum()
    flip_lvl = calculate_gamma_flip(grp, fut_spot)
    avg_iv = sum(atm_ivs) / len(atm_ivs) if atm_ivs else 0.16
    return {"df": grp, "etf": spot, "fut": fut_spot, "cw": grp.loc[grp["Net GEX ($M)"].idxmax()]["Futures Level"], "pw": grp.loc[grp["Net GEX ($M)"].idxmin()]["Futures Level"], "flip": flip_lvl, "net_gex": round(grp["Net GEX ($M)"].sum(), 2), "exp_move": round(fut_spot * avg_iv / math.sqrt(252), 1), "exp_lbl": active_exp_label, "reg": "🟢 Positive Gamma" if fut_spot >= flip_lvl else "🔴 Negative Gamma"}

def render_card(col, title, etf, futs, fb):
    with col:
        st.subheader(title)
        r = fetch_gex(etf, futs, fb, token, exp_filter == "0DTE / Front Expiration Only", strike_win) if token else None
        if r:
            st.metric(f"Live {futs[0]} Spot ({r['exp_lbl']})", f"{r['fut']:,.2f}", f"{etf}: ${r['etf']:.2f} • {r['reg']}")
            m1, m2, m3 = st.columns(3)
            m1.metric("🔴 Call Wall", f"{r['cw']:,.1f}")
            m2.metric("⚡ Gamma Flip", f"{r['flip']:,.1f}")
            m3.metric("🟢 Put Wall", f"{r['pw']:,.1f}")
            s1, s2 = st.columns(2)
            s1.metric("💰 Net GEX Total", f"${r['net_gex']:+,.2f}M")
            s2.metric("📏 Daily Exp. Move (±1σ)", f"±{r['exp_move']:,.1f} pts")
            df_c = r["df"].copy()
            top_pos = df_c[df_c["Net GEX ($M)"] > 0].nlargest(2, "Net GEX ($M)")
            top_neg = df_c[df_c["Net GEX ($M)"] < 0].nsmallest(2, "Net GEX ($M)")
            key_lvls = set(top_pos["Futures Level"]).union(set(top_neg["Futures Level"]))
            df_c["Highlight"] = df_c["Futures Level"].apply(lambda x: f"<b>{x:,.1f}</b>" if x in key_lvls else "")
            fig = px.bar(df_c, x="Futures Level", y="Net GEX ($M)", text="Highlight", hover_data=("ETF Strike",), color="Net GEX ($M)", color_continuous_scale=("#9b5de5", "#00bbf9"))
            fig.update_traces(textposition="outside", textfont=dict(size=16, color="#ffffff"), textangle=0, cliponaxis=False)
            fig.add_vline(x=r["flip"], line_dash="dash", line_color="#facc15", annotation_text="Flip", annotation_position="top left", annotation_font=dict(size=15, color="#facc15"))
            fig.add_vline(x=r["fut"], line_dash="solid", line_color="#ffffff", annotation_text="Spot", annotation_position="top right", annotation_font=dict(size=15, color="#ffffff"))
            fig.update_layout(showlegend=False, coloraxis_showscale=False, uniformtext_minsize=16, uniformtext_mode="show", xaxis=dict(tickfont=dict(size=14)), yaxis=dict(tickfont=dict(size=14)), margin=dict(t=55, b=35))
            st.plotly_chart(fig, use_container_width=True)
            sup_str = ", ".join(f"{x:,.1f}" for x in top_neg["Futures Level"]) or "None"
            res_str = ", ".join(f"{x:,.1f}" for x in top_pos["Futures Level"]) or "None"
            st.markdown(f"#### 🎯 Top Support: `{sup_str}` &nbsp;|&nbsp; Top Resistance: `{res_str}`")
            st.code(f"{futs[0]} | Put Wall: {r['pw']:,.1f} | Flip: {r['flip']:,.1f} | Spot: {r['fut']:,.1f} | Call Wall: {r['cw']:,.1f}", language="text")
        else:
            st.info(f"Connect Schwab in sidebar to load {futs[0]}.")




t1, t2, t3 = st.tabs(("⚡ Primary Indices (NQ & ES)", "📊 Broad Market (RTY & YM)", "🌟 Magnificent 7 Stocks"))
with t1:
    c1, c2 = st.columns(2)
    render_card(c1, "🍏 Nasdaq-100: /NQ", "QQQ", ("/NQH27", "/NQZ26", "/NQ"), 41.3)
    render_card(c2, "🇺🇸 S&P 500: /ES", "SPY", ("/ESH27", "/ESZ26", "/ES"), 10.0)
with t2:
    c3, c4 = st.columns(2)
    render_card(c3, "🚀 Russell 2000: /RTY", "IWM", ("/RTYH27", "/RTYZ26", "/RTY"), 10.0)
    render_card(c4, "🏛️ Dow Jones: /YM", "DIA", ("/YMH27", "/YMZ26", "/YM"), 100.0)
with t3:
    mag7_pick = st.selectbox("Select Magnificent 7 Stock", ("NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "META", "GOOGL"))
    m_col1, m_col2 = st.columns((2, 1))
    render_card(m_col1, f"📈 {mag7_pick} Dealer Gamma Profile", mag7_pick, (mag7_pick,), 1.0)
    with m_col2:
        st.info(f"💡 **How to Read {mag7_pick}:**\n\n* **White Line:** Live {mag7_pick} share price.\n* **Yellow Line:** Exact Gamma Flip strike.\n* **0DTE Toggle:** Use the sidebar to switch between weekly expiration and full open interest.")

if auto_refresh:
    time.sleep(120)
    st.rerun()


