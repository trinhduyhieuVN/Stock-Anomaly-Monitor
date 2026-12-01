"""Build frozen artifacts bundle and MANIFEST.json for live inference.

Reads existing historical research artifacts (NEVER modifies them) and creates:
    artifacts/live/MANIFEST.json
    artifacts/live/base_3symbols/
    artifacts/live/watchlist_5symbols/
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import shutil
import sys

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("build_manifest")


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    live_artifacts_dir = repo_root / "artifacts" / "live"
    live_artifacts_dir.mkdir(parents=True, exist_ok=True)

    base_src = repo_root / "artifacts" / "research" / "ai_outline" / "P04A_density_7ecdefcd440c"
    watchlist_src = repo_root / "artifacts" / "research" / "watchlist_model" / "gru6_20261013"

    if not base_src.exists():
        logger.error("Base model source directory missing: %s", base_src)
        return 1
    if not watchlist_src.exists():
        logger.error("Watchlist model source directory missing: %s", watchlist_src)
        return 1

    base_dest = live_artifacts_dir / "base_3symbols"
    watchlist_dest = live_artifacts_dir / "watchlist_5symbols"
    base_dest.mkdir(parents=True, exist_ok=True)
    watchlist_dest.mkdir(parents=True, exist_ok=True)

    # 1. Process base 3 symbols (FPT, HPG, VCB)
    base_files = {}
    for filename in ["model.pt", "scalers.joblib", "thresholds.json"]:
        src_file = base_src / filename
        dest_file = base_dest / filename
        shutil.copy2(src_file, dest_file)
        h = sha256_file(dest_file)
        base_files[filename] = {
            "path": str(dest_file.relative_to(repo_root)).replace("\\", "/"),
            "sha256": h,
            "size_bytes": dest_file.stat().st_size,
        }
        logger.info("Base 3symbols %s -> sha256=%s", filename, h)

    with open(base_dest / "thresholds.json", "r", encoding="utf-8") as f:
        base_thresh_raw = json.load(f)
    base_thresholds = {sym: float(v["threshold"]) for sym, v in base_thresh_raw.items()}

    # 2. Process watchlist 5 symbols (ACB, MBB, SSI, TCB, VNM)
    watchlist_files = {}
    for filename in ["model.pt", "scalers.joblib", "thresholds.json"]:
        src_file = watchlist_src / filename
        dest_file = watchlist_dest / filename
        shutil.copy2(src_file, dest_file)
        h = sha256_file(dest_file)
        watchlist_files[filename] = {
            "path": str(dest_file.relative_to(repo_root)).replace("\\", "/"),
            "sha256": h,
            "size_bytes": dest_file.stat().st_size,
        }
        logger.info("Watchlist 5symbols %s -> sha256=%s", filename, h)

    with open(watchlist_dest / "thresholds.json", "r", encoding="utf-8") as f:
        watchlist_thresh_raw = json.load(f)
    watchlist_thresholds = {sym: float(v["threshold"]) for sym, v in watchlist_thresh_raw.items()}

    # 3. Compute frozen volume_reference table (median over last 20 sessions per slot)
    import pandas as pd
    logger.info("Computing frozen volume reference table...")
    df3_path = repo_root / "data" / "processed" / "research" / "20261003T162807_9213dea1ce56" / "bars.parquet"
    df5_path = repo_root / "artifacts" / "research" / "watchlist_history" / "20261013" / "acquisition" / "bars.json"

    df3 = pd.read_parquet(df3_path)
    left3 = (df3.timestamp - pd.Timedelta(minutes=5)).dt.tz_convert("Asia/Ho_Chi_Minh")
    df3["slot"] = left3.dt.hour.map(lambda h: "morning" if h < 12 else "afternoon") + ":" + left3.dt.strftime("%H:%M")

    df5 = pd.read_json(df5_path)
    df5["timestamp"] = pd.to_datetime(df5["timestamp"], utc=True)
    left5 = (df5.timestamp - pd.Timedelta(minutes=5)).dt.tz_convert("Asia/Ho_Chi_Minh")
    df5["slot"] = left5.dt.hour.map(lambda h: "morning" if h < 12 else "afternoon") + ":" + left5.dt.strftime("%H:%M")

    vol_ref: dict[str, dict[str, float]] = {}
    for df_src, sym_list in [(df3, ["FPT", "HPG", "VCB"]), (df5, ["ACB", "MBB", "SSI", "TCB", "VNM"])]:
        for sym in sym_list:
            sdf = df_src[df_src.symbol == sym]
            vol_ref[sym] = {}
            for slot, rows in sdf.groupby("slot"):
                last_20 = rows.tail(20)
                vol_ref[sym][slot] = float(last_20.volume.median())

    vol_ref_path = live_artifacts_dir / "volume_reference.json"
    with open(vol_ref_path, "w", encoding="utf-8") as f:
        json.dump(vol_ref, f, indent=2)
    vol_ref_sha = sha256_file(vol_ref_path)
    logger.info("Frozen volume reference saved: %s (sha256=%s)", vol_ref_path, vol_ref_sha)

    # 4. Assemble MANIFEST.json
    now_utc = datetime.now(timezone.utc).isoformat()
    manifest = {
        "manifest_version": 1,
        "created_at": now_utc,
        "model_version": "20261014_v2_frozen",
        "feature_spec_version": "v1.0",
        "calibration_quantile": 0.98,
        "volume_reference_file": {
            "path": str(vol_ref_path.relative_to(repo_root)).replace("\\", "/"),
            "sha256": vol_ref_sha,
            "size_bytes": vol_ref_path.stat().st_size,
        },
        "models": {
            "base_3symbols": {
                "symbols": ["FPT", "HPG", "VCB"],
                "symbol_indices": {"FPT": 0, "HPG": 1, "VCB": 2},
                "history_length": 12,
                "feature_order": ["log_return", "range_ratio", "body_ratio", "volume_surprise"],
                "context_order": [
                    "lagged_volatility",
                    "past_trend",
                    "lagged_relative_volume",
                    "time_sin",
                    "time_cos",
                ],
                "files": base_files,
                "thresholds": base_thresholds,
            },
            "watchlist_5symbols": {
                "symbols": ["ACB", "MBB", "SSI", "TCB", "VNM"],
                "symbol_indices": {"ACB": 0, "MBB": 1, "SSI": 2, "TCB": 3, "VNM": 4},
                "history_length": 6,
                "feature_order": ["log_return", "range_ratio", "body_ratio", "volume_surprise"],
                "context_order": [
                    "lagged_volatility",
                    "past_trend",
                    "lagged_relative_volume",
                    "time_sin",
                    "time_cos",
                ],
                "files": watchlist_files,
                "thresholds": watchlist_thresholds,
            },
        },
    }

    manifest_path = live_artifacts_dir / "MANIFEST.json"
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    logger.info("Successfully created frozen manifest at %s", manifest_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
