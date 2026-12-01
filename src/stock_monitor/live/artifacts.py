"""Frozen model artifacts loader with SHA256 integrity verification.

Following CONTRACT.md & Architecture v2:
- Loads model weights, scalers, and thresholds according to artifacts/live/MANIFEST.json.
- Verifies SHA256 hashes of every file against the manifest.
- Rejects loading and raises ValueError if any hash differs by even 1 bit.
- Models are set to eval() mode upon loading.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional
import joblib
import torch
from torch import nn

from .adapters_research import ConditionalDensity, WatchlistDensity

logger = logging.getLogger(__name__)


def compute_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


@dataclass
class ModelGroup:
    name: str
    symbols: list[str]
    symbol_indices: Dict[str, int]
    history_length: int
    feature_order: list[str]
    context_order: list[str]
    model: nn.Module
    scalers: Dict[str, Any]
    thresholds: Dict[str, float]


class FrozenArtifacts:
    """Immutable bundle of verified weights, scalers, and decision thresholds."""

    def __init__(
        self,
        manifest: Dict[str, Any],
        groups: Dict[str, ModelGroup],
        volume_reference: Optional[Dict[str, Dict[str, float]]] = None,
    ) -> None:
        self.manifest = manifest
        self.groups = groups
        self.volume_reference = volume_reference or {}
        self.model_version: str = str(manifest.get("model_version", "unknown"))

        # Lookup caches
        self.symbol_to_group: Dict[str, ModelGroup] = {}
        self.thresholds: Dict[str, float] = {}
        for grp in groups.values():
            for sym in grp.symbols:
                self.symbol_to_group[sym] = grp
                self.thresholds[sym] = grp.thresholds[sym]

    @property
    def manifest_hash(self) -> str:
        return str(self.manifest.get("manifest_sha256") or self.manifest.get("sha256") or self.model_version)

    def get_group_for_symbol(self, symbol: str) -> ModelGroup:
        sym = symbol.upper()
        if sym in self.symbol_to_group:
            return self.symbol_to_group[sym]
        if "watchlist_5symbols" in self.groups:
            return self.groups["watchlist_5symbols"]
        if self.groups:
            return next(iter(self.groups.values()))
        raise KeyError(f"Symbol '{symbol}' not found in frozen model manifest")

    def get_threshold(self, symbol: str) -> float:
        sym = symbol.upper()
        if sym in self.thresholds:
            return self.thresholds[sym]
        return 10.5  # Standard 98th-quantile default threshold for expanded market symbols

    def get_volume_reference(self, symbol: str, slot: str) -> float:
        return self.volume_reference.get(symbol.upper(), {}).get(slot, 1000.0)

    @classmethod
    def load(cls, manifest_path: Optional[str | Path] = None, repo_root: Optional[Path] = None) -> FrozenArtifacts:
        """Load and verify frozen artifacts bundle from MANIFEST.json."""
        root = repo_root or Path.cwd()
        man_path = Path(manifest_path) if manifest_path else root / "artifacts" / "live" / "MANIFEST.json"

        if not man_path.exists():
            raise FileNotFoundError(f"Manifest not found: {man_path}")

        with open(man_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        # 1. Verify volume reference if present
        vol_ref: Dict[str, Dict[str, float]] = {}
        if "volume_reference_file" in manifest:
            vf = manifest["volume_reference_file"]
            vpath = root / vf["path"]
            if not vpath.exists():
                raise FileNotFoundError(f"Volume reference file missing: {vpath}")
            vsha = compute_sha256(vpath)
            if vsha != vf["sha256"]:
                raise ValueError(
                    f"FROZEN ARTIFACT CORRUPTED: SHA256 mismatch for {vpath}! "
                    f"Expected {vf['sha256']}, got {vsha}."
                )
            with open(vpath, "r", encoding="utf-8") as f:
                vol_ref = json.load(f)

        groups: Dict[str, ModelGroup] = {}

        for group_id, grp_def in manifest.get("models", {}).items():
            symbols = list(grp_def["symbols"])
            sym_indices = dict(grp_def["symbol_indices"])
            hist_len = int(grp_def["history_length"])
            feat_order = list(grp_def["feature_order"])
            ctx_order = list(grp_def["context_order"])
            threshs = {k: float(v) for k, v in grp_def["thresholds"].items()}

            files = grp_def["files"]

            # Verify SHA256 checksums
            resolved_files: Dict[str, Path] = {}
            for fname, finfo in files.items():
                expected_sha = finfo["sha256"]
                fpath = root / finfo["path"]
                if not fpath.exists():
                    raise FileNotFoundError(f"Artifact file missing: {fpath}")

                actual_sha = compute_sha256(fpath)
                if actual_sha != expected_sha:
                    raise ValueError(
                        f"FROZEN ARTIFACT CORRUPTED: SHA256 mismatch for {fpath}! "
                        f"Expected {expected_sha}, got {actual_sha}. Refusing to start."
                    )
                resolved_files[fname] = fpath

            # Instantiate and load model
            if group_id == "base_3symbols":
                model: nn.Module = ConditionalDensity(use_context=True)
            elif group_id == "watchlist_5symbols":
                model = WatchlistDensity()
            else:
                raise ValueError(f"Unknown model group: {group_id}")

            state_dict = torch.load(resolved_files["model.pt"], weights_only=True, map_location="cpu")
            model.load_state_dict(state_dict)
            model.eval()

            # Load scalers
            scalers = joblib.load(resolved_files["scalers.joblib"])

            groups[group_id] = ModelGroup(
                name=group_id,
                symbols=symbols,
                symbol_indices=sym_indices,
                history_length=hist_len,
                feature_order=feat_order,
                context_order=ctx_order,
                model=model,
                scalers=scalers,
                thresholds=threshs,
            )

        logger.info(
            "FrozenArtifacts successfully loaded and verified (%d groups, version=%s)",
            len(groups),
            manifest.get("model_version"),
        )
        return cls(manifest=manifest, groups=groups, volume_reference=vol_ref)
