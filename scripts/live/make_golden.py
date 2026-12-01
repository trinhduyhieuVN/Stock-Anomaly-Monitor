"""Generate golden test fixtures directly from historical data and research pipeline.

Creates:
    tests/live/fixtures/golden/golden_fpt.json
    tests/live/fixtures/golden/golden_ssi.json
"""
from __future__ import annotations

import json
from pathlib import Path
import numpy as np
import pandas as pd
import torch

from stock_monitor.live.artifacts import FrozenArtifacts
from stock_monitor.live.features import get_slot_for_bar


def make_golden():
    repo_root = Path(__file__).resolve().parents[2]
    out_dir = repo_root / "tests" / "live" / "fixtures" / "golden"
    out_dir.mkdir(parents=True, exist_ok=True)

    artifacts = FrozenArtifacts.load(repo_root=repo_root)

    # 1. Generate Golden for FPT (13 history bars + 1 target bar = 14 bars on 2026-05-04)
    df3_path = repo_root / "data" / "processed" / "research" / "20261003T162807_9213dea1ce56" / "bars.parquet"
    df3 = pd.read_parquet(df3_path)
    fpt_bars = df3[(df3.symbol == "FPT") & (df3.session_id == "2026-05-04")].sort_values("timestamp").reset_index(drop=True)
    fpt_slice = fpt_bars.iloc[:14].copy()

    fpt_raw_bars = []
    for idx, r in fpt_slice.iterrows():
        fpt_raw_bars.append({
            "symbol": str(r.symbol),
            "timestamp": r.timestamp.isoformat(),
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
            "volume": int(r.volume),
            "session_id": str(r.session_id),
        })

    # Golden feature math
    fpt_history = fpt_slice.iloc[:13]
    fpt_target = fpt_slice.iloc[13]

    X_list = []
    for i in range(1, 13):
        curr = fpt_history.iloc[i]
        prev = fpt_history.iloc[i - 1]
        slot = get_slot_for_bar(curr.timestamp)
        vref = artifacts.get_volume_reference("FPT", slot)
        lr = np.log(curr.close / prev.close)
        rr = (curr.high - curr.low) / curr.open
        br = (curr.close - curr.open) / curr.open
        vs = np.log1p(curr.volume) - np.log1p(vref)
        X_list.append([lr, rr, br, vs])

    target_slot = get_slot_for_bar(fpt_target.timestamp)
    target_vref = artifacts.get_volume_reference("FPT", target_slot)
    y = [
        float(np.log(fpt_target.close / fpt_history.iloc[-1].close)),
        float((fpt_target.high - fpt_target.low) / fpt_target.open),
        float((fpt_target.close - fpt_target.open) / fpt_target.open),
        float(np.log1p(fpt_target.volume) - np.log1p(target_vref)),
    ]

    log_rets = [row[0] for row in X_list]
    import zoneinfo
    ict_time = fpt_history.iloc[-1].timestamp.astimezone(zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh"))
    angle = 2.0 * np.pi * (ict_time.hour * 60 + ict_time.minute) / 1440.0
    context = [
        float(np.std(log_rets, ddof=0)),
        float(np.mean(log_rets)),
        float(X_list[-1][3]),
        float(np.sin(angle)),
        float(np.cos(angle)),
    ]

    # Calculate model score
    grp_fpt = artifacts.get_group_for_symbol("FPT")
    X_arr = np.array([X_list], dtype=np.float64)
    y_arr = np.array([y], dtype=np.float64)
    ctx_arr = np.array([context], dtype=np.float64)

    X_scaled = grp_fpt.scalers["feature"].transform(X_arr.reshape(-1, 4)).reshape(1, 12, 4)
    y_scaled = grp_fpt.scalers["feature"].transform(y_arr)
    ctx_scaled = grp_fpt.scalers["context"].transform(ctx_arr)

    with torch.inference_mode():
        loc, scale = grp_fpt.model(
            torch.tensor(X_scaled, dtype=torch.float32),
            torch.tensor(ctx_scaled, dtype=torch.float32),
            torch.tensor([grp_fpt.symbol_indices["FPT"]], dtype=torch.long),
        )
        dist = torch.distributions.StudentT(5.0, loc, scale)
        comp_nll = -dist.log_prob(torch.tensor(y_scaled, dtype=torch.float32))
        score = float(comp_nll.sum().item())

    golden_fpt = {
        "symbol": "FPT",
        "bars": fpt_raw_bars,
        "X": X_list,
        "y": y,
        "context": context,
        "score": score,
        "threshold": grp_fpt.thresholds["FPT"],
        "is_anomaly": (score > grp_fpt.thresholds["FPT"]),
    }

    with open(out_dir / "golden_fpt.json", "w", encoding="utf-8") as f:
        json.dump(golden_fpt, f, indent=2)

    print(f"Generated golden_fpt.json: score={score:.4f}, threshold={grp_fpt.thresholds['FPT']:.4f}")

    # 2. Generate Golden for SSI (7 history bars + 1 target bar = 8 bars)
    df5_path = repo_root / "artifacts" / "research" / "watchlist_history" / "20261013" / "acquisition" / "bars.json"
    df5 = pd.read_json(df5_path)
    df5["timestamp"] = pd.to_datetime(df5["timestamp"], utc=True)
    ssi_bars = df5[(df5.symbol == "SSI")].sort_values("timestamp").reset_index(drop=True)
    ssi_slice = ssi_bars.iloc[:8].copy()

    ssi_raw_bars = []
    for idx, r in ssi_slice.iterrows():
        ssi_raw_bars.append({
            "symbol": str(r.symbol),
            "timestamp": r.timestamp.isoformat(),
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
            "volume": int(r.volume),
            "session_id": str(r.get("session_id", "2026-04-01")),
        })

    ssi_history = ssi_slice.iloc[:7]
    ssi_target = ssi_slice.iloc[7]

    X_ssi_list = []
    for i in range(1, 7):
        curr = ssi_history.iloc[i]
        prev = ssi_history.iloc[i - 1]
        slot = get_slot_for_bar(curr.timestamp)
        vref = artifacts.get_volume_reference("SSI", slot)
        lr = np.log(curr.close / prev.close)
        rr = (curr.high - curr.low) / curr.open
        br = (curr.close - curr.open) / curr.open
        vs = np.log1p(curr.volume) - np.log1p(vref)
        X_ssi_list.append([lr, rr, br, vs])

    ssi_target_slot = get_slot_for_bar(ssi_target.timestamp)
    ssi_target_vref = artifacts.get_volume_reference("SSI", ssi_target_slot)
    y_ssi = [
        float(np.log(ssi_target.close / ssi_history.iloc[-1].close)),
        float((ssi_target.high - ssi_target.low) / ssi_target.open),
        float((ssi_target.close - ssi_target.open) / ssi_target.open),
        float(np.log1p(ssi_target.volume) - np.log1p(ssi_target_vref)),
    ]

    log_rets_ssi = [row[0] for row in X_ssi_list]
    ict_time_ssi = ssi_history.iloc[-1].timestamp.astimezone(zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh"))
    angle_ssi = 2.0 * np.pi * (ict_time_ssi.hour * 60 + ict_time_ssi.minute) / 1440.0
    context_ssi = [
        float(np.std(log_rets_ssi, ddof=0)),
        float(np.mean(log_rets_ssi)),
        float(X_ssi_list[-1][3]),
        float(np.sin(angle_ssi)),
        float(np.cos(angle_ssi)),
    ]

    grp_ssi = artifacts.get_group_for_symbol("SSI")
    X_ssi_arr = np.array([X_ssi_list], dtype=np.float64)
    y_ssi_arr = np.array([y_ssi], dtype=np.float64)
    ctx_ssi_arr = np.array([context_ssi], dtype=np.float64)

    X_ssi_scaled = grp_ssi.scalers["feature"].transform(X_ssi_arr.reshape(-1, 4)).reshape(1, 6, 4)
    y_ssi_scaled = grp_ssi.scalers["feature"].transform(y_ssi_arr)
    ctx_ssi_scaled = grp_ssi.scalers["context"].transform(ctx_ssi_arr)

    with torch.inference_mode():
        loc_ssi, scale_ssi = grp_ssi.model(
            torch.tensor(X_ssi_scaled, dtype=torch.float32),
            torch.tensor(ctx_ssi_scaled, dtype=torch.float32),
            torch.tensor([grp_ssi.symbol_indices["SSI"]], dtype=torch.long),
        )
        dist_ssi = torch.distributions.StudentT(5.0, loc_ssi, scale_ssi)
        comp_nll_ssi = -dist_ssi.log_prob(torch.tensor(y_ssi_scaled, dtype=torch.float32))
        score_ssi = float(comp_nll_ssi.sum().item())

    golden_ssi = {
        "symbol": "SSI",
        "bars": ssi_raw_bars,
        "X": X_ssi_list,
        "y": y_ssi,
        "context": context_ssi,
        "score": score_ssi,
        "threshold": grp_ssi.thresholds["SSI"],
        "is_anomaly": (score_ssi > grp_ssi.thresholds["SSI"]),
    }

    with open(out_dir / "golden_ssi.json", "w", encoding="utf-8") as f:
        json.dump(golden_ssi, f, indent=2)

    print(f"Generated golden_ssi.json: score={score_ssi:.4f}, threshold={grp_ssi.thresholds['SSI']:.4f}")


if __name__ == "__main__":
    make_golden()
