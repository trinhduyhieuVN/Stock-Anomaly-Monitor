"""Research isolation adapter.

This module is the SOLE authorized bridge between the new live streaming pipeline
and legacy research modules (src/stock_monitor/research/).
No other module in src/stock_monitor/live/ may directly import from research.
Enforced by tests/live/test_import_boundary.py.
"""
from __future__ import annotations

import torch
from torch import nn

from stock_monitor.features import FEATURE_ORDER, compute_features
from stock_monitor.research.density_model import ConditionalDensity

SYMBOLS_5 = ("ACB", "MBB", "SSI", "TCB", "VNM")


class WatchlistDensity(ConditionalDensity):
    """Clean WatchlistDensity implementation isolated from legacy script dependencies.

    Equivalent to src/stock_monitor/research/watchlist_model.WatchlistDensity without
    the heavy dependency chain on scripts.verify_demo_manifest.
    """
    def __init__(self) -> None:
        super().__init__(use_context=True)
        self.symbol_embedding = nn.Embedding(len(SYMBOLS_5), 4)

    def forward(
        self,
        history: torch.Tensor,
        context: torch.Tensor,
        symbols: torch.Tensor,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        _, hidden = self.encoder(history)
        parameters = self.head(torch.cat((hidden[-1], context, self.symbol_embedding(symbols)), dim=1))
        return parameters[:, :4], nn.functional.softplus(parameters[:, 4:]) + 0.001


__all__ = [
    "FEATURE_ORDER",
    "compute_features",
    "ConditionalDensity",
    "WatchlistDensity",
]
