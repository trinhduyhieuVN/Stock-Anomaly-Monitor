"""Unified local demo: synthetic v2 and separately pinned historical v1."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import uuid

import pandas as pd
import streamlit as st

from stock_monitor.io import DataContractError
from stock_monitor.upgrade.contracts import utc_time
from stock_monitor.upgrade.journal import Journal
from stock_monitor.upgrade.ui_service import load_ui_bundle, replay_session, filtered_events, event_csv, forecast_view
from stock_monitor.research.presentation import KINDS, STAGES, LABELS, OUTCOMES, local_time, explain, event_table, timeline_figure
from stock_monitor.research.navigation import render_journal, render_data
from stock_monitor.research.history_ui import render_history
from stock_monitor.research.analysis_ui import render_summary, render_explanation

ROOT = Path(__file__).resolve().parent


def table(frame):
    st.dataframe(frame.style.format(precision=4, na_rep="—"), hide_index=True, width="stretch", placeholder="—")


@st.cache_data(show_spinner=False, max_entries=128)
def snapshot_at(bundle_key, symbol, session, cutoff, journal_path, _bundle):
    # Bundle is verified on EVERY rerun before cache access; reviews queried fresh.
    return replay_session(_bundle, Journal(journal_path), symbol=symbol, session_id=session, as_of=cutoff)


def clear_source_state():
    for key in list(st.session_state):
        if key.startswith("research_") and key not in {"research_source", "research_level", "research_help_open", "research_area"}:
            del st.session_state[key]


def full_session():
    st.session_state.research_mode = "Toàn phiên có sẵn"


def help_visibility(show):
    st.session_state.research_help_open = show


def reset_filters():
    # Recovery changes only filters, never source, T, model or persisted review.
    st.session_state.research_kinds = list(KINDS)
    st.session_state.research_review_filter = "all"


st.set_page_config(page_title="Nghiên cứu biến động", layout="wide")
st.title("Nghiên cứu biến động")
st.caption("Công cụ chọn điểm và đoạn để rà soát, không kết luận gian lận và không khuyến nghị giao dịch.")
st.sidebar.subheader("Nguồn & cách xem")
source = st.sidebar.selectbox("Nguồn dữ liệu", ["Giả lập để học cách dùng", "Lịch sử thật", "Trực tiếp (Live Realtime)"],
                              key="research_source", on_change=clear_source_state)
level = st.sidebar.radio("Mức thông tin", ["Cơ bản", "Nghiên cứu"], key="research_level", horizontal=True)
st.sidebar.button("Xem hướng dẫn", on_click=help_visibility, args=(True,), width="stretch")
area = st.radio("Khu vực", ["Quan sát", "Nhật ký rà soát", "Dữ liệu & nghiên cứu"], horizontal=True, key="research_area")
if source == "Trực tiếp (Live Realtime)":
    from stock_monitor.live.dashboard.app_live import render_live_dashboard
    render_live_dashboard()
    st.stop()
if source == "Lịch sử thật":
    render_history(ROOT, level=level, area=area, full_session=full_session, help_visibility=help_visibility, reset_filters=reset_filters)
    st.stop()
if source != "Giả lập để học cách dùng":
    st.session_state.research_export_csv = b""
    st.warning("Phiên thử nghiệm chưa mở trong demo offline. Chưa có đủ bằng chứng lịch phiên, quyền nguồn và độ trễ nhận dữ liệu.")
    st.info("Chọn Giả lập để học cách dùng hoặc Lịch sử thật. Không gọi provider và không đổi replay thành LIVE.")
    st.stop()
st.info("GIẢ LẬP / SYNTHETIC · Nến 5 phút · Offline, không phải LIVE · Giá và khối lượng là đơn vị giả lập.")
with st.expander("Lần đầu dùng? Đọc nhanh cách xem", expanded=st.session_state.get("research_help_open", True)):
    st.write("1. Chọn mã và ngày ở thanh bên. Mặc định xem toàn phiên để thấy đầy đủ nến.")
    st.write("2. Chọn một sự kiện bên dưới biểu đồ. Đọc điều đáng chú ý, phương pháp đánh dấu và giới hạn bằng chứng.")
    st.write("3. Ghi nhận xét ở Rà soát. Chuyển sang Nghiên cứu nếu cần mẫu tham chiếu, dự báo và phiên bản kỹ thuật.")
    st.button("Ẩn hướng dẫn", on_click=help_visibility, args=(False,))
    st.caption("Có thể mở lại bằng Xem hướng dẫn. Chỉ nhớ lựa chọn trong phiên local, không thu dữ liệu sử dụng.")
try:
    config_name = os.environ.get("STOCK_MONITOR_RESEARCH_CONFIG", "configs/upgrade_ui.json")
    bundle = load_ui_bundle(ROOT, config_name)
    journal_name = os.environ.get("STOCK_MONITOR_RESEARCH_JOURNAL", ".local/research_ui")
    journal_directory = (ROOT / journal_name).resolve()
    if not journal_directory.is_relative_to(ROOT):
        raise DataContractError("Nhật ký phải nằm trong project")
    journal_path = journal_directory / bundle["key"] / "synthetic" / "journal.sqlite"
    journal = Journal(journal_path)
except (OSError, ValueError, KeyError, TypeError, DataContractError, sqlite3.Error) as exc:
    st.session_state.research_export_csv = b""
    st.error(f"Dữ liệu đã ghim hoặc nhật ký không hợp lệ: {exc}")
    st.info("Kiểm tra cấu hình research và manifest demo/upgrade_ui; không bỏ kiểm hash hoặc upload model để vượt lỗi.")
    st.stop()
st.sidebar.subheader("Mã & thời gian")
symbol = st.sidebar.selectbox("Mã cổ phiếu", ["FPT", "HPG", "VCB"], key="research_symbol")
session = st.sidebar.selectbox("Ngày giả lập", bundle["sessions"], key="research_session")
mode = st.sidebar.radio("Phạm vi thời gian", ["Toàn phiên có sẵn", "Replay tại T"], key="research_mode")
timeline = sorted({row["available_at"] for row in bundle["rows"] if row["symbol"] == symbol and row["session_id"] == session}, key=utc_time)
context = (bundle["key"], symbol, session)
if st.session_state.get("research_context") != context:
    st.session_state.research_context = context
    st.session_state.research_cursor = 0
    for key in ("research_event", "research_selected_event", "research_reviewer", "research_reason", "research_reference", "research_saved", "research_journal_csv"):
        st.session_state.pop(key, None)


def move(reset=False):
    st.session_state.research_cursor = 0 if reset else min(st.session_state.research_cursor + 1, len(timeline) - 1)


replay = mode == "Replay tại T"
with st.sidebar.expander("Điều khiển Replay", expanded=replay):
    st.select_slider("Đã biết đến T (UTC+7)", options=list(range(len(timeline))), key="research_cursor",
                     format_func=lambda i: local_time(timeline[i]), disabled=not replay)
    st.button("Bước tiếp", on_click=move, disabled=not replay or st.session_state.research_cursor == len(timeline) - 1,
              type="primary" if replay else "secondary", width="stretch")
    st.button("Về nến đầu", on_click=move, kwargs={"reset": True}, disabled=not replay, width="stretch")
    st.caption("Chọn Replay tại T để xem từng nến. Toàn phiên giữ đầy đủ nến đã có, không phải LIVE.")
logical_cutoff = timeline[st.session_state.research_cursor] if replay else timeline[-1]
cutoff = logical_cutoff if replay else datetime.now(timezone.utc).isoformat()
st.write(f"{symbol} · {session} · Dữ liệu đã nhận đến {local_time(logical_cutoff)} UTC+7. " +
           ("Replay chỉ dùng thông tin đã đến T; nhận xét viết sau T sẽ không xuất hiện." if replay else "Toàn phiên lịch sử giả lập; nhận xét được ghi theo giờ hiện tại."))
try:
    snapshot = snapshot_at(bundle["key"], symbol, session, logical_cutoff, str(journal_path), bundle)
    if not replay:
        ids = {row["event_id"] for row in snapshot["events"]}
        snapshot["as_of"] = cutoff
        snapshot["reviews"] = [row for row in journal.query("reviews", as_of=cutoff, symbol=symbol) if row["event_id"] in ids]
except (OSError, ValueError, KeyError, TypeError, DataContractError, sqlite3.Error) as exc:
    st.session_state.research_export_csv = b""
    st.error(f"Dừng rà soát vì dữ liệu không hợp lệ: {exc}")
    st.stop()
with st.sidebar.expander("Bộ lọc nâng cao"):
    kinds = st.multiselect("Loại sự kiện", list(KINDS), default=list(KINDS), format_func=KINDS.get, key="research_kinds")
    review_filter = st.selectbox("Nhận xét", ["all", "reviewed", "unreviewed"],
        format_func={"all": "Tất cả", "reviewed": "Đã có nhận xét", "unreviewed": "Chưa có nhận xét"}.get, key="research_review_filter")
    st.caption("Bộ lọc chỉ đổi danh sách sự kiện, không xóa nến hay thay ngưỡng.")
events = filtered_events(snapshot, kinds=kinds, stages=["initial", "post_event"], review_status=review_filter)
st.session_state.research_export_csv = event_csv(events)
if "research_event" in st.session_state:
    # Streamlit cleans widget state when its area is hidden; keep the selection
    # separately without keeping an old-source event alive after context changes.
    st.session_state.research_selected_event = st.session_state.research_event
if area == "Nhật ký rà soát":
    render_journal(snapshot, bundle_key=bundle["key"], symbol=symbol, session=session, replay=replay)
    st.stop()
st.session_state.research_journal_csv = b""
if area == "Dữ liệu & nghiên cứu":
    render_data(bundle, snapshot, config_name=config_name, journal_path=journal_path, root=ROOT)
    st.stop()
bars = snapshot["bars"]
st.subheader("Nến và các vùng cần xem")
st.caption(f"{len(bars)} nến đã biết · {len(events)} sự kiện theo bộ lọc. Không coi các đoạn chồng lấn là nhiều lần phát hiện đúng.")
if replay and len(bars) <= 1:
    st.info("Bạn đang ở nến đầu, không phải lỗi tải. Bước tiếp để thấy thêm nến hoặc Xem toàn phiên.")
    st.button("Xem toàn phiên", on_click=full_session, type="primary", width="stretch")
st.plotly_chart(timeline_figure(bars, events), width="stretch", theme=None, config={"displaylogo": False})
st.caption("Xanh: đóng ≥ mở; đỏ: đóng < mở. Râu nến là giá cao/thấp. Hình thoi vàng: điểm cần xem; vùng tím: đoạn đã biết, chưa phải ranh giới cuối cùng. Rê chuột để xem OHLC.")
render_summary(bars, symbol=symbol, session_id=session, as_of=logical_cutoff, source_mode="SYNTHETIC", level=level)
st.subheader("Chọn sự kiện để hiểu lý do")
table(event_table(events))
st.download_button("Tải các sự kiện đang xem (CSV)", st.session_state.research_export_csv,
                   file_name=f"synthetic_{symbol}_{session}.csv", mime="text/csv")
st.caption("Dấu — là chưa có giá trị hoặc không áp dụng, không phải số 0. CSV giữ dữ liệu gốc và tên kỹ thuật.")
if not events:
    st.info("Không có sự kiện theo bộ lọc này. Chọn thêm loại sự kiện hoặc Tất cả nhận xét; không giảm ngưỡng để tạo cảnh báo.")
    st.button("Đặt lại bộ lọc", on_click=reset_filters)
    st.stop()
lookup = {f"{local_time(row['event_end'])} · {KINDS[row['kind']]} · v{row['version']} · {row['event_id'][:8]}": row for row in events}
if st.session_state.get("research_event") not in lookup:
    saved = st.session_state.get("research_selected_event")
    st.session_state.research_event = saved if saved in lookup else next((key for key, row in lookup.items() if row["kind"] in {"point", "collective"}), next(iter(lookup)))
event = lookup[st.selectbox("Sự kiện cần xem", list(lookup), key="research_event")]
st.session_state.research_selected_event = st.session_state.research_event
detail = snapshot["details"][event["event_id"]]
message = explain(event, detail)
st.subheader(message["title"])
st.write(message["observation"])
st.write("Phương pháp: " + message["method"])
st.write(f"So với mẫu tham chiếu giả lập theo mã: {detail['point_reference_count']} mẫu điểm, {detail['joint_reference_count']} mẫu đoạn; cần ít nhất 100 mẫu cho từng phép so sánh. Chưa đủ mẫu/nến thì không kết luận.")
st.write("Giới hạn bằng chứng: " + message["missing"])
render_explanation(bars, event, detail, as_of=logical_cutoff, source_mode="SYNTHETIC")
if level == "Nghiên cứu":
    with st.expander("Điểm số, bối cảnh và ứng viên", expanded=True):
        st.write(message["evidence"])
        st.write(f"Mẫu tham chiếu điểm: {detail['point_reference_count']} · đoạn: {detail['joint_reference_count']} (tối thiểu 100).")
        st.caption("Context là proxy giá/volume quá khứ; không phải mô hình v1 robust/IF/LSTM hay xác suất theo bối cảnh.")
        context_rows = snapshot["context"].loc[snapshot["context"].timestamp.eq(pd.Timestamp(event["event_end"]))]
        table(context_rows[["context_end", "past_trend", "lagged_volatility", "lagged_relative_volume", "context_eligible", "context_reason", "volume_history_count"]])
        before = bars.loc[bars.timestamp.le(pd.Timestamp(event["event_end"])) & bars.segment_id.eq(event["segment_id"])].tail(7)
        table(before[["timestamp", "open", "high", "low", "close", "volume", "bar_revision"]])
        point = [{"raw_score": row["raw_score"], "admissible": row["admissible"]} for row in detail["candidates"] if "length" not in row]
        suffix = [{key: value for key, value in row.items() if key != "record"} for row in detail["candidates"] if "length" in row]
        if point:
            st.write("Ứng viên điểm")
            table(pd.DataFrame(point))
        if suffix:
            st.write("Ứng viên đoạn")
            table(pd.DataFrame(suffix))
        if not point and not suffix:
            st.info("Chưa đủ nến trong cùng đoạn để tạo ứng viên; không dùng tương lai để lấp chỗ thiếu.")
    with st.expander("Dự báo và kết quả đã nhận"):
        rows = forecast_view(snapshot, event, bundle)
        for status in sorted({row["status"] for row in rows}):
            st.write(OUTCOMES.get(status, "Không chấm kết quả: thiếu nến đích hoặc vượt ranh giới phiên/đoạn"))
        if rows:
            table(pd.DataFrame(rows))
        else:
            st.info("Nhận origin quá trễ để dự báo trước nến đích; không tạo dự báo sau khi đã biết kết quả.")
        st.caption("Dự báo lợi suất 0 không phải giá bằng 0. Kết quả nhận sau chỉ bổ sung bằng chứng, không sửa loại/điểm ban đầu. Không có đo độ trễ LIVE ở đây.")
    with st.expander("Phiên bản và tin đã biết tại T"):
        versions = [row for row in snapshot["versions"] if row["event_id"] == event["event_id"]]
        table(pd.DataFrame(versions))
        if snapshot["news"]:
            table(pd.DataFrame(snapshot["news"]))
        else:
            st.write("Chưa có tin đã biết tại T. Không suy ra quan hệ nhân quả từ tin giả lập.")
        with st.expander("Bản ghi gốc để kiểm toán (giữ null)"):
            st.json(versions)
st.subheader("Rà soát của bạn")
reviews = [row for row in snapshot["reviews"] if (row["event_id"], row["event_version"]) == (event["event_id"], event["version"])]
if st.session_state.pop("research_saved", False):
    st.success("Đã lưu nhận xét mới theo giờ hiện tại; bản cũ không bị sửa.")
if reviews:
    table(pd.DataFrame(reviews))
else:
    st.caption("Chưa có nhận xét cho phiên bản này ở thời điểm đang xem.")
if replay:
    st.info("Chuyển Toàn phiên có sẵn để viết nhận xét. Replay không hiển thị nhận xét từ tương lai.")
else:
    with st.form("research_review_form"):
        reviewer = st.text_input("Người rà soát", key="research_reviewer")
        reviewer_kind = st.selectbox("Cách rà soát", ["human", "ai_assisted"],
                                    format_func={"human": "Người trực tiếp", "ai_assisted": "Có AI hỗ trợ"}.get)
        label = st.selectbox("Nhận định", list(LABELS), format_func=LABELS.get)
        reason = st.text_area("Lý do và bằng chứng", key="research_reason")
        reference = st.text_input("Link tham chiếu (nếu có)", key="research_reference")
        submitted = st.form_submit_button("Lưu nhận xét mới", type="primary", width="stretch")
    if submitted:
        stamp = datetime.now(timezone.utc).isoformat()
        review = {"schema_version": 2, "review_id": uuid.uuid4().hex, "event_id": event["event_id"], "event_version": event["version"],
                  "reviewer": reviewer, "reviewer_kind": reviewer_kind, "label": label, "reason": reason,
                  "reviewed_at": stamp, "available_at": stamp, "reference_url": reference}
        try:
            journal.append("reviews", review)
            st.session_state.research_saved = True
            st.rerun()
        except (DataContractError, ValueError, sqlite3.Error) as exc:
            st.error(f"Chưa lưu nhận xét: {exc}. Nhập tên và lý do; nhãn AI hỗ trợ không được coi là nhãn chuyên gia.")
