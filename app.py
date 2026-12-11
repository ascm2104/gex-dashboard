import streamlit as st
import pandas as pd
import plotly.express as px
import datetime, time, json, os, requests, base64, urllib.parse
import xml.etree.ElementTree as ET

st.set_page_config(layout="wide", page_title="Institutional Futures GEX Cockpit")

HOST = "api." + "schwabapi.com"
TOKEN_FILE = "schwab_token.json"

col_title, col_refresh, col_clock = st.columns((3, 1, 1))
with col_title:
    st.title("⚡ Institutional Futures GEX Cockpit")
    st.caption("Live Dealer Hedging Walls • NQ • ES • RTY • YM")
with col_refresh:
    auto_refresh = st.checkbox("🔄 Auto-Refresh (2m)", value=False)
    if st.button("Refresh Now"):
        st.rerun()
with col_clock:
    now = datetime.datetime.now()
    st.metric(label="⏰ System Time (UTC)", value=now.strftime("%H:%M:%S"), delta=now.strftime("%a, %b %d"))

st.markdown("---")
st.sidebar.header("🔑 Schwab 7-Day Connection")

default_key = st.secrets.get("SCHWAB_APP_KEY", "") if hasattr(st, "secrets") else ""
default_sec = st.secrets.get("SCHWAB_APP_SECRET", "") if hasattr(st, "secrets") else ""

app_key = st.sidebar.text_input("App Key (Client ID)", value=default_key, type="password")
app_secret = st.sidebar.text_input("App Secret", value=default_sec, type="password")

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

def fetch_gex(etf, fut_symbols, fallback, tok):
    res = requests.get("https://" + HOST + "/marketdata/v1/chains", headers={"Authorization": f"Bearer {tok}"}, params={"symbol": etf, "strikeCount": "20", "strategy": "SINGLE"}, timeout=10)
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
                qd = q_json.get(sym, {}).get("quote", {})
                lp = qd.get("lastPrice") or qd.get("mark")
                if lp and float(lp) > 0:
                    fut_spot, ratio = float(lp), float(lp) / spot
                    break
    except Exception:
        pass
    recs = []
    for m_key, mult in (("callExpDateMap", 1), ("putExpDateMap", -1)):
        for exp in data.get(m_key, {}).values():
            for k, clist in exp.items():
                for c in clist:
                    gex = float(c.get("gamma", 0)) * float(c.get("openInterest", 0)) * 100 * spot * 0.01 * mult
                    recs.append({"ETF Strike": float(k), "Futures Level": round(float(k) * ratio, 1), "Net GEX ($M)": gex / 1e6})
    df = pd.DataFrame(recs)
    if df.empty:
        return None
    grp = df.groupby(list(("ETF Strike", "Futures Level")), as_index=False).sum()
    return {"df": grp, "etf": spot, "fut": fut_spot, "cw": grp.loc[grp["Net GEX ($M)"].idxmax()]["Futures Level"], "pw": grp.loc[grp["Net GEX ($M)"].idxmin()]["Futures Level"], "reg": "🟢 Positive Gamma" if grp["Net GEX ($M)"].sum() >= 0 else "🔴 Negative Gamma"}

def render_card(col, title, etf, futs, fb):
    with col:
        st.subheader(title)
        r = fetch_gex(etf, futs, fb, token) if token else None
        if r:
            st.metric(f"Live {futs[0]} Spot", f"{r['fut']:,.2f}", f"{etf}: ${r['etf']:.2f} • {r['reg']}")
            m1, m2 = st.columns(2)
            m1.metric("🔴 Call Wall (Res)", f"{r['cw']:,.1f}")
            m2.metric("🟢 Put Wall (Sup)", f"{r['pw']:,.1f}")
            fig = px.bar(r["df"], x="Futures Level", y="Net GEX ($M)", hover_data=("ETF Strike",), color="Net GEX ($M)", color_continuous_scale=("#9b5de5", "#00bbf9"))
            fig.update_layout(showlegend=False, coloraxis_showscale=False)
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info(f"Connect Schwab in sidebar to load {futs[0]}.")

main_col, news_col = st.columns((3, 1))
with main_col:
    t1, t2 = st.tabs(("⚡ Primary Indices (NQ & ES)", "📊 Broad Market (RTY & YM)"))
    with t1:
        c1, c2 = st.columns(2)
        render_card(c1, "🍏 Nasdaq-100: /NQ", "QQQ", ("/NQZ26", "/NQH27", "/NQ"), 41.3)
        render_card(c2, "🇺🇸 S&P 500: /ES", "SPY", ("/ESZ26", "/ESH27", "/ES"), 10.0)
    with t2:
        c3, c4 = st.columns(2)
        render_card(c3, "🚀 Russell 2000: /RTY", "IWM", ("/RTYZ26", "/RTYH27", "/RTY"), 10.0)
        render_card(c4, "🏛️ Dow Jones: /YM", "DIA", ("/YMZ26", "/YMH27", "/YM"), 100.0)

with news_col:
    st.subheader("📰 Live Market Wire")
    try:
        rss = "https://" + "https://marketwatch.com" + "/marketwatch/topstories/"
        root = ET.fromstring(requests.get(rss, headers={"User-Agent": "Mozilla/5.0"}, timeout=5).content)
        for item in root.findall(".//item")[:6]:
            st.markdown(f"🔹 **[{item.find('title').text}]({item.find('link').text})**")
            st.markdown("---")
    except Exception:
        st.caption("News refreshing on next cycle.")

if auto_refresh:
    time.sleep(120)
    st.rerun()
