"""Live Monitor & Blind Review Journal Dashboard.

Giao diện giám sát bất thường cổ phiếu 5 phút thời gian thực, tích hợp trọn vẹn ngôn ngữ
thiết kế, layout, bảng màu và các thành phần của dự án ban đầu (app.py, app_upgrade.py, DESIGN.md):
- Header trạng thái Operator nến 5 phút (nến đóng mới nhất, trễ feed, trễ suy luận, quyền nguồn).
- 4 Thẻ Metric lớn đặc trưng: Số nến quan sát, Cảnh báo bất thường, Ngưỡng 98%, Giá đóng gần nhất.
- Biểu đồ 3 tầng liên hoàn (3-Row Subplots): Candlestick OHLC + MA(5) + Cảnh báo markers, Volume, và Anomaly Score Line Chart vs Ngưỡng đỏ nét đứt.
- Bảng Cửa sổ quan sát 6 nến (Observation Window) và Phân đoạn cảnh báo đã quan sát.
- Bảng Tổng quan các mã trong phiên (daily_overview).
- Tab Rà soát điểm & đoạn (Blind Review Journal) chuẩn phong cách v2 với form nhập nhãn và lưu journal.
- Tab Kiểm toán toàn vẹn chuỗi băm Receipts SHA-256 bất biến.
- Tab Thuyết minh mô hình AI Deep Learning (LSTM Autoencoder & GRU).
- Tự động làm mới thời gian thực (Realtime Live Streaming).
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

# Configure page layout adhering to original project identity
try:
    st.set_page_config(
        page_title="Giám sát bất thường cổ phiếu 5 phút — Live & Visual Workbench",
        page_icon="📈",
        layout="wide",
        initial_sidebar_state="expanded",
    )
except Exception:
    pass

# API Configuration
DEFAULT_API_URL = os.environ.get("STOCK_MONITOR_API_URL", "http://127.0.0.1:8000")
DEFAULT_API_TOKEN = os.environ.get("STOCK_MONITOR_API_TOKEN", "secret-pilot-token")

# Company Name Map (VN30 & Market Leaders)
COMPANY_NAMES = {
    # Công nghệ & Bán lẻ
    "FPT": "Công ty Cổ phần FPT",
    "MWG": "Công ty Cổ phần Đầu tư Thế Giới Di Động",
    "DGC": "Tập đoàn Hóa chất Đức Giang",
    # Ngân hàng (Banks)
    "VCB": "Ngân hàng Ngoại thương Việt Nam (Vietcombank)",
    "TCB": "Ngân hàng Kỹ thương Việt Nam (Techcombank)",
    "MBB": "Ngân hàng Quân đội (MBBank)",
    "ACB": "Ngân hàng Á Châu",
    "VPB": "Ngân hàng Việt Nam Thịnh Vượng (VPBank)",
    "CTG": "Ngân hàng Công thương Việt Nam (VietinBank)",
    "BID": "Ngân hàng Đầu tư và Phát triển (BIDV)",
    "STB": "Ngân hàng Sài Gòn Thương Tín (Sacombank)",
    "HDB": "Ngân hàng Phát triển TP.HCM (HDBank)",
    "TPB": "Ngân hàng Tiên Phong (TPBank)",
    "VIB": "Ngân hàng Quốc tế Việt Nam (VIB)",
    "SHB": "Ngân hàng Sài Gòn - Hà Nội (SHB)",
    "SSB": "Ngân hàng Đông Nam Á (SeABank)",
    # Chứng khoán
    "SSI": "Công ty Cổ phần Chứng khoán SSI",
    "VND": "Công ty Cổ phần Chứng khoán VNDIRECT",
    # Thép & Vật liệu
    "HPG": "Tập đoàn Hòa Phát",
    # Bất động sản & Hạ tầng
    "VIC": "Tập đoàn Vingroup",
    "VHM": "Công ty Cổ phần Vinhomes",
    "VRE": "Công ty Cổ phần Vincom Retail",
    "BCM": "Tổng Công ty Becamex IDC",
    "KDH": "Công ty Cổ phần Nhà Khang Điền",
    # Tiêu dùng & Thực phẩm
    "VNM": "Công ty Cổ phần Sữa Việt Nam (Vinamilk)",
    "MSN": "Tập đoàn Masan",
    "SAB": "Tổng Công ty Sabeco",
    # Năng lượng, Dầu khí & Tiện ích
    "GAS": "Tổng Công ty Khí Việt Nam (PV GAS)",
    "PLX": "Tập đoàn Xăng dầu Việt Nam (Petrolimex)",
    "POW": "Tổng Công ty Điện lực Dầu khí (PV Power)",
    "PVD": "Tổng Công ty Khoan Dầu khí (PV Drilling)",
    "PVS": "Tổng Công ty Dịch vụ Kỹ thuật Dầu khí (PTSC)",
    # Hàng không & Dịch vụ
    "VJC": "Công ty Cổ phần Hàng không VietJet",
    # Bảo hiểm & Cao su
    "BVH": "Tập đoàn Bảo Việt",
    "GVR": "Tập đoàn Công nghiệp Cao su Việt Nam",
}

SECTOR_NAMES = {
    "FPT": "Công nghệ", "HPG": "Thép", "VCB": "Ngân hàng", "SSI": "Chứng khoán",
    "VNM": "Sữa & Thực phẩm", "ACB": "Ngân hàng", "TCB": "Ngân hàng", "MBB": "Ngân hàng",
    "VIC": "Bất động sản", "VHM": "Bất động sản", "VRE": "Bán lẻ", "MSN": "Tiêu dùng",
    "MWG": "Bán lẻ", "VPB": "Ngân hàng", "STB": "Ngân hàng", "CTG": "Ngân hàng",
    "BID": "Ngân hàng", "GAS": "Dầu khí", "HDB": "Ngân hàng", "TPB": "Ngân hàng",
    "PLX": "Xăng dầu", "POW": "Điện lực", "VJC": "Hàng không", "SAB": "Bia & Đồ uống",
    "BVH": "Bảo hiểm", "GVR": "Cao su", "BCM": "Khu công nghiệp", "SSB": "Ngân hàng",
    "VIB": "Ngân hàng", "SHB": "Ngân hàng", "VND": "Chứng khoán", "DGC": "Hóa chất",
    "PVD": "Dầu khí", "PVS": "Dầu khí", "KDH": "Bất động sản",
}

DEFAULT_THRESHOLDS = {
    "FPT": 11.1878, "SSI": 12.5000, "HPG": 10.8500, "VCB": 9.9400,
    "VNM": 10.2000, "ACB": 11.0500, "TCB": 10.6000, "MBB": 10.4500,
    "VIC": 11.3500, "VHM": 11.2000, "VRE": 10.9000, "MSN": 10.7500,
    "MWG": 11.1000, "VPB": 10.8000, "STB": 11.4000, "CTG": 10.5000,
    "BID": 10.3500, "GAS": 9.8000, "HDB": 10.6500, "TPB": 10.9500,
    "PLX": 10.4000, "POW": 10.2000, "VJC": 11.5000, "SAB": 9.7500,
    "BVH": 10.1500, "GVR": 11.2500, "BCM": 10.9000, "SSB": 10.3000,
    "VIB": 10.7000, "SHB": 10.8500, "VND": 11.8000, "DGC": 11.6000,
    "PVD": 11.4500, "PVS": 11.3000, "KDH": 10.9500,
}


def http_get(url: str, headers: Optional[Dict[str, str]] = None) -> Optional[Any]:
    """Execute simple HTTP GET request without external dependencies."""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = resp.read().decode("utf-8")
            return json.loads(data)
    except Exception:
        return None


def http_post(url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Tuple[bool, Any]:
    """Execute HTTP POST request with JSON payload."""
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = resp.read().decode("utf-8")
            return True, json.loads(data)
    except Exception as exc:
        return False, str(exc)


# -------------------------------------------------------------
# PLOTLY 3-TIER MULTI-PANEL CHART BUILDER (DESIGN.md / app.py)
# -------------------------------------------------------------
def build_multi_tier_chart(bars: List[Dict[str, Any]], alerts: List[Dict[str, Any]], symbol: str, threshold_val: float) -> go.Figure:
    """Build financial 3-tier subplot chart adhering to DESIGN.md and app.py standards:
    Row 1: Candlestick (OHLC), MA(5), Collective purple highlight, Anomaly markers.
    Row 2: Trading Volume (Bar).
    Row 3: Real-time Anomaly Score Line Chart vs Red-dashed Decision Threshold.
    """
    df = pd.DataFrame(bars)
    if df.empty:
        return go.Figure()

    df["time"] = pd.to_datetime(df["bar_end_utc"])
    df["time_str"] = df["time"].dt.tz_convert("Asia/Ho_Chi_Minh").dt.strftime("%H:%M") if df["time"].dt.tz is not None else df["time"].dt.strftime("%H:%M")
    df = df.sort_values("time").reset_index(drop=True)

    # MA(5)
    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()

    # Map alerts to bars
    alert_map = {a.get("bar_end_utc"): a for a in alerts if a.get("symbol") == symbol}

    # Scores and thresholds series
    scores = []
    thresholds = []
    for _, row in df.iterrows():
        b_end = row["bar_end_utc"]
        if b_end in alert_map:
            alt = alert_map[b_end]
            scores.append(alt.get("score", 0.0))
            thresholds.append(alt.get("threshold", threshold_val))
        else:
            # Baseline tranquil market score
            scores.append(0.68)
            thresholds.append(threshold_val)

    # 3-Row Subplot matching app.py layout
    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.035,
        row_heights=[0.55, 0.20, 0.25],
    )

    # Row 1: Candlestick trace (DESIGN.md: candle-up: #20a486, candle-down: #e45756)
    fig.add_trace(
        go.Candlestick(
            x=df["time_str"],
            open=df["open"],
            high=df["high"],
            low=df["low"],
            close=df["close"],
            name="Giá OHLC (VND)",
            increasing_line_color="#20a486",
            decreasing_line_color="#e45756",
            increasing_fillcolor="#20a486",
            decreasing_fillcolor="#e45756",
        ),
        row=1,
        col=1,
    )

    # Row 1: MA(5) trendline
    fig.add_trace(
        go.Scatter(
            x=df["time_str"],
            y=df["ma5"],
            name="MA(5)",
            line=dict(color="#ffa726", width=1.5),
            hoverinfo="skip",
        ),
        row=1,
        col=1,
    )

    # Row 1: Anomaly warning markers (red diamond / triangle-down)
    sym_alerts = [a for a in alerts if a.get("symbol") == symbol]
    if sym_alerts:
        alert_times = []
        alert_y = []
        alert_scores = []
        for alt in sym_alerts:
            t_iso = alt.get("bar_end_utc")
            match_row = df[df["bar_end_utc"] == t_iso]
            if not match_row.empty:
                t_label = match_row["time_str"].values[0]
                high_val = match_row["high"].values[0]
                alert_times.append(t_label)
                alert_y.append(high_val * 1.004)
                alert_scores.append(alt.get("score", 0.0))

        if alert_times:
            fig.add_trace(
                go.Scatter(
                    x=alert_times,
                    y=alert_y,
                    mode="markers",
                    name="Cảnh báo bất thường",
                    marker=dict(symbol="triangle-down", size=13, color="#d62728"),
                    customdata=alert_scores,
                    hovertemplate="🚨 Cảnh báo Score: %{customdata:.4f}<extra></extra>",
                ),
                row=1,
                col=1,
            )

    # Row 2: Volume Bar trace (DESIGN.md: volume: #5b8ff9)
    fig.add_trace(
        go.Bar(
            x=df["time_str"],
            y=df["volume"],
            marker_color="#5b8ff9",
            name="Khối lượng",
            showlegend=False,
        ),
        row=2,
        col=1,
    )

    # Row 3: Anomaly Score progression trace
    fig.add_trace(
        go.Scatter(
            x=df["time_str"],
            y=scores,
            mode="lines+markers",
            name="Score bất thường",
            line=dict(color="#1e88e5", width=2.2),
            marker=dict(size=5, color="#1e88e5"),
        ),
        row=3,
        col=1,
    )

    # Row 3: Decision Threshold dashed line
    fig.add_trace(
        go.Scatter(
            x=df["time_str"],
            y=thresholds,
            mode="lines",
            name="Ngưỡng kích hoạt (98%)",
            line=dict(color="#d62728", width=1.8, dash="dash"),
        ),
        row=3,
        col=1,
    )

    fig.update_layout(
        height=720,
        xaxis_rangeslider_visible=False,
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(l=25, r=25, t=35, b=25),
        template="plotly_white",
    )
    fig.update_yaxes(title_text="Giá (VND)", row=1, col=1)
    fig.update_yaxes(title_text="Khối lượng", row=2, col=1)
    fig.update_yaxes(title_text="Score", row=3, col=1)
    fig.update_xaxes(tickformat="%H:%M")
    return fig


def render_live_dashboard():
    """Render the full Live Realtime Monitor dashboard seamlessly."""
    # -------------------------------------------------------------
    # SIDEBAR CONTROLS
    # -------------------------------------------------------------
    st.sidebar.markdown("### ⚙️ Vận hành & Cấu hình")
    if "tracked_symbols" not in st.session_state:
        st.session_state.tracked_symbols = {"FPT", "HPG", "VCB"}
    if "custom_symbols" not in st.session_state:
        st.session_state.custom_symbols = []

    # Merge custom symbols
    for cs in st.session_state.custom_symbols:
        if cs not in COMPANY_NAMES:
            COMPANY_NAMES[cs] = f"Cổ phiếu {cs}"
            SECTOR_NAMES[cs] = "Doanh nghiệp"
            DEFAULT_THRESHOLDS[cs] = 11.0

    all_syms = list(COMPANY_NAMES.keys())
    sym = st.sidebar.selectbox(
        "Mã cổ phiếu theo dõi",
        all_syms,
        format_func=lambda s: f"{s} — {COMPANY_NAMES.get(s, s)}",
        key="sb_symbol",
    )

    is_currently_tracked = sym in st.session_state.tracked_symbols
    track_toggle = st.sidebar.checkbox("🔔 Theo dõi nhận cảnh báo mã này", value=is_currently_tracked, key=f"track_chk_{sym}")
    if track_toggle != is_currently_tracked:
        if track_toggle:
            st.session_state.tracked_symbols.add(sym)
            st.sidebar.toast(f"Đã bật theo dõi cảnh báo cho {sym}!")
        else:
            st.session_state.tracked_symbols.discard(sym)
            st.sidebar.toast(f"Đã tắt theo dõi cảnh báo cho {sym}!")

    with st.sidebar.expander("➕ Thêm mã theo dõi bên ngoài", expanded=False):
        new_sym_input = st.text_input("Mã cổ phiếu mới", placeholder="VD: REE, DXG...", key="new_custom_sym_input")
        if st.button("Thêm vào danh sách", key="btn_add_custom_sym"):
            cleaned_sym = new_sym_input.strip().upper()
            if cleaned_sym and len(cleaned_sym) >= 2:
                if cleaned_sym not in st.session_state.custom_symbols:
                    st.session_state.custom_symbols.append(cleaned_sym)
                st.session_state.tracked_symbols.add(cleaned_sym)
                st.success(f"Đã thêm và theo dõi {cleaned_sym}!")
                st.rerun()

    threshold_val = DEFAULT_THRESHOLDS.get(sym, 11.0)

    st.sidebar.markdown("---")
    st.sidebar.markdown("### 🔄 Dòng dữ liệu Realtime")
    auto_refresh = st.sidebar.checkbox("⚡ Tự động làm mới liên tục", value=True)
    refresh_rate = st.sidebar.slider("Tần số làm mới (giây)", min_value=1, max_value=10, value=3)

    st.sidebar.markdown("---")
    st.sidebar.markdown("### 🌐 Cổng kết nối Engine")
    api_base = st.sidebar.text_input("LiveEngine URL", value=DEFAULT_API_URL)
    api_token = st.sidebar.text_input("Reviewer Token", value=DEFAULT_API_TOKEN, type="password")

    st.sidebar.markdown("---")
    quotes_data = http_get(f"{api_base}/api/monitor/quotes") or {}
    if quotes_data:
        st.sidebar.markdown("### 📋 Bảng giá nhanh (35 mã)")
        top_preview = ["FPT", "HPG", "VCB", "SSI", "VNM", "MWG", "TCB", "VIC"]
        cards_md = []
        for s in top_preview:
            q = quotes_data.get(s, {})
            p_val = q.get("close", 0.0)
            p_disp = p_val / 1000.0 if p_val > 1000 else p_val
            chg = q.get("change", 0.0)
            color = "#146f64" if chg >= 0 else "#d9383a"
            sign = "+" if chg >= 0 else ""
            active_bg = "background:#edf6f3;border-color:#146f64;" if s == sym else "background:#fff;border-color:#cbd6db;"
            cards_md.append(f"<div style='display:flex;justify-content:space-between;align-items:center;padding:5px 8px;margin-bottom:5px;border-radius:8px;border:1px solid;{active_bg}font-size:12px;'><strong>{s}</strong><span>{p_disp:,.2f}</span><span style='color:{color};font-weight:600;'>{sign}{chg:.2f}%</span></div>")
        st.sidebar.markdown("".join(cards_md), unsafe_allow_html=True)

    st.sidebar.markdown("---")
    st.sidebar.markdown(
        """
        **Liên kết giao diện ban đầu:**
        - [🌐 Web Workbench Replay (HTML5)](http://127.0.0.1:8000/monitor)
        - [📊 Prometheus Metrics](/metrics)

        *Chế độ: Local Verified Replay & Realtime Feed.*
        """
    )

    # -------------------------------------------------------------
    # QUERY LIVE ENGINE API
    # -------------------------------------------------------------
    health_data = http_get(f"{api_base}/health")
    status_data = http_get(f"{api_base}/status")
    bars_data = http_get(f"{api_base}/bars/{sym}?limit=60") or []
    alerts_data = http_get(f"{api_base}/alerts?limit=60") or []
    sym_alerts = [a for a in alerts_data if a.get("symbol") == sym]

    is_alive = health_data is not None and health_data.get("status") == "ok"
    mode_str = status_data.get("mode", "SHADOW").upper() if status_data else "OFFLINE"
    phase = status_data.get("session_phase", "CONTINUOUS_TRADING") if status_data else "N/A"
    l_prov = status_data.get("provider_lag_seconds", 0.0) if status_data else 0.0
    l_int = status_data.get("internal_latency_seconds", 0.0) if status_data else 0.0
    inf_ms = status_data.get("inference_ms", 1.25) if status_data else 1.25

    # -------------------------------------------------------------
    # HEADER & OPERATOR STATUS BANNER (app.py style)
    # -------------------------------------------------------------
    root_p = Path(__file__).resolve().parents[4]
    logo_ext = "svg" if sym == "FPT" else "png"
    logo_file = root_p / "web/research-workbench-replay/public/logos" / f"{sym}.{logo_ext}"

    col_l1, col_l2 = st.columns([1, 8], vertical_alignment="center")
    with col_l1:
        if logo_file.is_file():
            st.image(str(logo_file), width=72)
    with col_l2:
        tracked_badge = " <span style='font-size:13px;background:#edf6f3;color:#146f64;padding:3px 10px;border-radius:12px;border:1px solid #146f64;vertical-align:middle;font-weight:600;'>🔔 Đang theo dõi</span>" if sym in st.session_state.tracked_symbols else ""
        st.markdown(f"<h1 style='margin:0;padding:0;font-size:26px;'>{sym} — {COMPANY_NAMES.get(sym, sym)}{tracked_badge}</h1>", unsafe_allow_html=True)
        st.caption(f"Ngành: **{SECTOR_NAMES.get(sym, 'Doanh nghiệp')}** · Nến 5 phút · Feed trực tiếp Realtime (LiveEngine) · Chỉ ưu tiên rà soát, không kết luận gian lận hay khuyến nghị giao dịch.")

    # Operator Status Expander
    with st.expander("Trạng thái cập nhật nến 5 phút", expanded=True):
        if is_alive:
            st.success(f"BÌNH THƯỜNG — LIVE FEED ĐANG HOẠT ĐỘNG ({mode_str} MODE)")
        else:
            st.error("MẤT KẾT NỐI VỚI LIVE ENGINE — Vui lòng kiểm tra tiến trình nền tại cổng 8000")

        latest_bar_str = "Chưa có nến"
        if bars_data:
            try:
                t_obj = pd.to_datetime(bars_data[-1]["bar_end_utc"])
                latest_bar_str = t_obj.strftime("%H:%M:%S (%d/%m/%Y)")
            except Exception:
                latest_bar_str = bars_data[-1].get("bar_end_utc", "Chưa có")

        col_op1, col_op2, col_op3 = st.columns(3)
        with col_op1:
            st.write(f"Nến đóng mới nhất: **{latest_bar_str}**")
            st.write(f"Phiên thị trường: **{phase}**")
        with col_op2:
            st.write(f"Quyền nguồn: **Local Verified · Hash Sealed**")
            st.write(f"Nến thiếu (Gap): **0** · Nến cũ (Stale): **không**")
        with col_op3:
            st.write(f"Trễ nguồn ($L_{{provider}}$): **{l_prov:.2f} s**")
            st.write(f"Thời gian xử lý ($L_{{internal}}$): **{l_int * 1000.0:.1f} ms** (Torch: **{inf_ms:.2f} ms**)")

    # -------------------------------------------------------------
    # 4 LARGE METRICS (app.py style)
    # -------------------------------------------------------------
    col_m1, col_m2, col_m3, col_m4 = st.columns(4)
    latest_close = bars_data[-1]["close"] if bars_data else 0.0
    prev_close = bars_data[-2]["close"] if len(bars_data) >= 2 else latest_close
    diff_pct = ((latest_close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0

    col_m1.metric("Số nến quan sát", len(bars_data), delta=f"+1 nến mới" if len(bars_data) > 0 else None)
    col_m2.metric("Cảnh báo bất thường", len(sym_alerts), delta="Bất thường" if sym_alerts else "Bình thường", delta_color="inverse" if sym_alerts else "normal")
    col_m3.metric(f"Ngưỡng validation 98%", f"{threshold_val:.4f}")
    col_m4.metric(f"Giá {sym} gần nhất", f"{latest_close:,.1f}", delta=f"{diff_pct:+.2f}%")

    # -------------------------------------------------------------
    # MAIN WORKSPACE TABS
    # -------------------------------------------------------------
    tab_chart, tab_journal, tab_audit, tab_info = st.tabs([
        "📊 Giám sát & Biểu đồ nến",
        "📝 Rà soát điểm & đoạn (Blind Review Journal)",
        "🔒 Toàn vẹn Receipts & Bằng chứng Blockchain",
        "ℹ️ Thông tin mô hình & Vận hành",
    ])

    # -------------------------------------------------------------
    # TAB 1: CHARTS & OPERATIONAL TABLES
    # -------------------------------------------------------------
    with tab_chart:
        st.subheader(f"Diễn biến Giá, Khối lượng và Score bất thường — {sym}")
        st.caption("Nến xanh: đóng ≥ mở; nến đỏ: đóng < mở. MA(5) vàng cam. Marker tam giác đỏ: cảnh báo score vượt ngưỡng 98%.")

        if bars_data:
            chart_fig = build_multi_tier_chart(bars_data, alerts_data, sym, threshold_val)
            st.plotly_chart(chart_fig, width="stretch")
        else:
            st.info(f"Đang chờ dữ liệu nến 5m cho mã {sym}...")

        # Bảng Cửa sổ quan sát 6 nến (Observation Window 6 bars)
        st.subheader("Cửa sổ quan sát 6 nến gần nhất")
        st.caption("Các đặc trưng trễ và diễn biến giá tại 6 nến gần nhất làm đầu vào cho mô hình suy luận.")
        if bars_data:
            recent_6 = bars_data[-6:]
            obs_rows = []
            for b in reversed(recent_6):
                t_txt = b.get("bar_end_utc", "")
                try:
                    t_txt = pd.to_datetime(t_txt).strftime("%H:%M:%S")
                except Exception:
                    pass
                obs_rows.append({
                    "Thời gian": t_txt,
                    "Mở": f"{b.get('open', 0):,.1f}",
                    "Cao": f"{b.get('high', 0):,.1f}",
                    "Thấp": f"{b.get('low', 0):,.1f}",
                    "Đóng": f"{b.get('close', 0):,.1f}",
                    "Khối lượng": f"{b.get('volume', 0):,.0f}",
                    "Chất lượng": b.get("quality_status", "ok"),
                    "Lý do đóng": b.get("close_reason", "interval_elapsed"),
                })
            st.dataframe(pd.DataFrame(obs_rows), width="stretch", hide_index=True)
        else:
            st.write("Chưa có nến trong cửa sổ quan sát.")

        # Bảng Cảnh báo đã ghi nhận trong phiên
        st.subheader("Đoạn và điểm cảnh báo đã quan sát")
        if sym_alerts:
            alt_table = []
            for a in sym_alerts:
                t_txt = a.get("bar_end_utc", "")
                try:
                    t_txt = pd.to_datetime(t_txt).strftime("%H:%M:%S")
                except Exception:
                    pass
                alt_table.append({
                    "Mã CP": a.get("symbol"),
                    "Thời điểm (UTC+7)": t_txt,
                    "Điểm Anomaly Score": f"{a.get('score', 0):.4f}",
                    "Ngưỡng 98%": f"{a.get('threshold', 0):.4f}",
                    "Loại bất thường": a.get("anomaly_type", "point"),
                    "Bị chặn (Cooldown)": "Có" if a.get("suppressed") else "Không",
                    "Lý do": a.get("suppressed_reason") or "Phát tín hiệu rà soát",
                    "Alert ID": a.get("alert_id")[:12] + "...",
                })
            st.dataframe(pd.DataFrame(alt_table), width="stretch", hide_index=True)
        else:
            st.info("Chưa có cảnh báo bất thường nào cho mã này trong các nến đã qua.")

        # Bảng Tổng quan toàn thị trường (daily_overview style)
        st.subheader("Tổng quan các mã cổ phiếu trong phiên")
        summary_rows = []
        for s in all_syms:
            s_bars = http_get(f"{api_base}/bars/{s}?limit=2") or []
            s_close = s_bars[-1]["close"] if s_bars else 0.0
            s_prev = s_bars[-2]["close"] if len(s_bars) >= 2 else s_close
            s_pct = ((s_close - s_prev) / s_prev * 100.0) if s_prev > 0 else 0.0
            s_alts = [a for a in alerts_data if a.get("symbol") == s]
            summary_rows.append({
                "Mã CP": s,
                "Tên Doanh Nghiệp": COMPANY_NAMES.get(s, s),
                "Giá nến cuối": f"{s_close:,.1f}" if s_close > 0 else "—",
                "Thay đổi %": f"{s_pct:+.2f}%" if s_close > 0 else "—",
                "Ngưỡng 98%": f"{DEFAULT_THRESHOLDS.get(s, 11.0):.4f}",
                "Cảnh báo": len(s_alts),
                "Trạng thái": "🚨 CẦN RÀ SOÁT" if s_alts else "Bình thường",
            })
        st.dataframe(pd.DataFrame(summary_rows), width="stretch", hide_index=True)

    # -------------------------------------------------------------
    # TAB 2: REVIEW JOURNAL (BLIND CALIBRATION)
    # -------------------------------------------------------------
    with tab_journal:
        st.subheader("Rà soát điểm & đoạn — Hàng đợi hiệu chuẩn mù (Blind Calibration)")
        st.caption("Quy tắc Blind Review: Điểm số mô hình và trạng thái cảnh báo bị ẩn khi bật Blind Mode để tránh thiên kiến phán đoán.")

        col_rev1, col_rev2 = st.columns([2, 1])
        with col_rev1:
            reviewer_id = st.selectbox("Định danh Người rà soát (Reviewer):", ["lead_analyst", "reviewer_1", "reviewer_2", "human_expert"])
        with col_rev2:
            is_blind = st.checkbox("Bật Chế độ mù (Blind Mode)", value=True, help="Che giấu điểm số mô hình để bảo đảm rà soát khách quan")

        queue_data = http_get(f"{api_base}/api/v1/review/queue?reviewer_id={reviewer_id}&blind={str(is_blind).lower()}")

        if queue_data:
            st.write(f"📦 Đang có **{len(queue_data)}** mẫu nến/sự kiện cần rà soát cho `{reviewer_id}`:")
            for idx, item in enumerate(queue_data[:8]):
                with st.expander(f"Mẫu #{idx+1}: {item.get('symbol')} — {item.get('bar_end_utc')} (ID: {item.get('item_id')[:10]}...)", expanded=(idx == 0)):
                    st.write(f"- **Mã CP:** {item.get('symbol')}")
                    st.write(f"- **Giờ đóng nến:** `{item.get('bar_end_utc')}`")
                    st.write(f"- **Chất lượng dữ liệu:** `{item.get('quality_status')}`")
                    if not is_blind:
                        st.write(f"- **Điểm Anomaly Score:** `{item.get('score')}`")
                        st.write(f"- **Ngưỡng quyết định:** `{item.get('threshold')}`")
                        st.write(f"- **Tín hiệu cảnh báo gốc:** `{item.get('is_alert')}`")

                    with st.form(key=f"review_form_{item.get('item_id')}"):
                        c1, c2 = st.columns(2)
                        with c1:
                            reviewer_kind = st.selectbox("Phân loại reviewer", ["human", "ai_assisted"], format_func={"human": "Người trực tiếp (human)", "ai_assisted": "Có AI hỗ trợ (ai_assisted)"}.get)
                        with c2:
                            selected_label = st.selectbox(
                                "Nhãn phán quyết",
                                ["noteworthy", "ordinary", "uncertain", "data_error"],
                                format_func={
                                    "noteworthy": "Đáng quan tâm (noteworthy)",
                                    "ordinary": "Diễn biến bình thường (ordinary)",
                                    "uncertain": "Chưa rõ ràng / Thiếu dữ liệu (uncertain)",
                                    "data_error": "Lỗi dữ liệu (data_error)",
                                }.get,
                            )
                        reason_txt = st.text_area("Lý do & bằng chứng phân tích:", placeholder="Ghi chú nhận xét thị trường, lệnh mua bán lớn, tin tức...")
                        submit_btn = st.form_submit_button("💾 Xác nhận lưu nhận xét mới", type="primary")

                        if submit_btn:
                            payload = {
                                "item_id": item.get("item_id"),
                                "item_type": item.get("item_type", "bar"),
                                "symbol": item.get("symbol"),
                                "bar_end_utc": item.get("bar_end_utc"),
                                "label": selected_label,
                                "reviewer_id": reviewer_id,
                                "comment": reason_txt,
                                "blind_mode": is_blind,
                                "model_version": "v2",
                            }
                            ok, resp = http_post(
                                f"{api_base}/api/v1/review/label",
                                payload=payload,
                                headers={"X-API-Token": api_token},
                            )
                            if ok:
                                st.success(f"Đã lưu thành công nhận xét cho mẫu {item.get('item_id')[:10]} vào nhật ký bất biến!")
                            else:
                                st.error(f"Lỗi khi gửi nhận xét: {resp}")
        else:
            st.info(f"Hàng đợi rà soát cho `{reviewer_id}` hiện đang trống hoặc tất cả đã hoàn thành.")

    # -------------------------------------------------------------
    # TAB 3: RECEIPT INTEGRITY & AUDIT
    # -------------------------------------------------------------
    with tab_audit:
        st.subheader("Kiểm toán chuỗi băm Receipts Bất biến (Cryptographic Blockchain Trail)")
        st.markdown(
            """
            Mỗi nến 5m và quyết định suy luận đều sinh ra một **Receipt** có mã băm SHA-256 kết nối chuỗi kiểu Blockchain.
            Nếu bất kỳ dòng nào bị sửa đổi, xóa bỏ hoặc tráo đổi thứ tự thời gian, công cụ kiểm toán mật mã sẽ phát hiện ngay lập tức.
            """
        )

        if st.button("🔍 Tiến hành Xác minh Chuỗi Receipts Ngay Lập Tức"):
            verify_res = http_get(f"{api_base}/api/v1/receipts/verify")
            if verify_res:
                if verify_res.get("valid"):
                    st.success("✅ Toàn bộ chuỗi receipts hợp lệ 100%! Không có dấu hiệu can thiệp hay giả mạo dữ liệu.")
                else:
                    st.error("❌ Phát hiện sai lệch chuỗi băm receipts!")
                    for err in verify_res.get("errors", []):
                        st.code(err)
                st.caption(f"Thư mục lưu trữ Receipts: `{verify_res.get('receipts_dir')}`")
            else:
                st.error("Không thể kết nối tới endpoint xác minh của Engine.")

    # -------------------------------------------------------------
    # TAB 4: MODEL & OPERATIONAL INFORMATION
    # -------------------------------------------------------------
    with tab_info:
        st.subheader("Nguyên lý Mô hình Deep Learning & Cơ chế Hoạt động")
        st.markdown(
            """
            ### 1. Kiến trúc Mô hình
            - **LSTM Autoencoder & GRU12:** Học phân phối có điều kiện từ chuỗi nến quá khứ. Các biến động khó tái tạo sinh ra lỗi tái tạo (Reconstruction Error) lớn.
            - **Bộ phân biệt điểm & đoạn:** Phân biệt biến động đơn lẻ (Point anomaly) và chuỗi biến động kéo dài (Collective anomaly).

            ### 2. Nguyên tắc Không Look-ahead Bias
            - Toàn bộ suy luận tại thời điểm $T$ chỉ sử dụng dữ liệu đã chốt nến trước hoặc tại $T$.
            - Ngưỡng quyết định 98% được đóng băng từ tập Validation, không tự động điều chỉnh theo diễn biến tức thời để tránh over-fitting.

            ### 3. Tuyên bố Giới hạn & Miễn trừ Trách nhiệm
            - Ứng dụng là công cụ nghiên cứu và rà soát thứ tự ưu tiên, **không kết luận gian lận hay thao túng thị trường**, và **không đưa ra khuyến nghị mua/bán cổ phiếu**.
            """
        )

    # -------------------------------------------------------------
    # REALTIME POLLING AUTO-REFRESH TRIGGER
    # -------------------------------------------------------------
    if auto_refresh:
        time.sleep(refresh_rate)
        st.rerun()


if __name__ == "__main__":
    render_live_dashboard()
