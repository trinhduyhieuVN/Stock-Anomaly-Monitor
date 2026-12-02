"""Read and cache the public Vietstock price-board snapshots."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import logging
import re
from threading import Lock
from time import monotonic

import requests

BOARDS = (
    "https://banggia.vietstock.vn/bang-gia/hose",
    "https://banggia.vietstock.vn/bang-gia/vn30",
)
CACHE_SECONDS = 60
REQUEST_TIMEOUT = 5
MAX_PAGE_BYTES = 2_000_000
_FIELDS = {
    "reference": "basicP", "ceiling": "ceilP", "floor": "floorP",
    "close": "lastP", "last_volume": "lastV", "change": "lastC",
    "open": "openP", "high": "highP", "low": "lowP",
    "total_volume": "tVol", "total_value": "tVal",
    "foreign_buy": "foreignBV", "foreign_sell": "foreignOV",
}
_LEVELS = tuple(
    f"{side}{field}{level}" for side in ("b", "o")
    for field in ("P", "V") for level in range(1, 4)
)
_RAW_FIELDS = {*_FIELDS.values(), *_LEVELS, "lastPC"}

_log = logging.getLogger(__name__)
_lock = Lock()
_cached = None
_expires_at = 0.0


class _BoardParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.quotes = {}
        self._in_board = False
        self._symbol = None
        self._fields = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tbody":
            self._in_board = attrs.get("id") == "price-board-body"
        elif self._in_board and tag == "tr":
            symbol = attrs.get("data-symbol") or ""
            self._symbol = symbol if re.fullmatch(r"[A-Z0-9]{2,8}", symbol) else None
            self._fields = {}
        elif self._symbol and tag == "span":
            key = (attrs.get("id") or "").partition("-")[0]
            value = attrs.get("data-value") or ""
            if key in _RAW_FIELDS and re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,30})?", value):
                if key == "lastPC":
                    self._fields[key] = float(value)
                elif "." not in value:
                    self._fields[key] = int(value)

    def handle_endtag(self, tag):
        if tag == "tbody":
            self._in_board = False
            self._symbol = None
        elif tag == "tr" and self._symbol:
            if (self._fields.get("basicP") or 0) > 0:
                row = {name: self._fields.get(key) for name, key in _FIELDS.items()}
                row["change_pct"] = self._fields.get("lastPC")
                for name, side in (("bids", "b"), ("asks", "o")):
                    row[name] = [
                        {"price": self._fields.get(f"{side}P{i}"), "volume": self._fields.get(f"{side}V{i}")}
                        for i in range(1, 4)
                    ]
                self.quotes[self._symbol] = row
            self._symbol = None


def parse_board(html: str) -> dict:
    parser = _BoardParser()
    parser.feed(html)
    parser.close()
    return parser.quotes


def _download_board(url: str) -> dict:
    body = bytearray()
    with requests.get(url, timeout=REQUEST_TIMEOUT, stream=True) as response:
        response.raise_for_status()
        for chunk in response.iter_content(chunk_size=16384):
            body.extend(chunk)
            if len(body) > MAX_PAGE_BYTES:
                raise ValueError("Vietstock board exceeded the response size limit")
    return parse_board(body.decode("utf-8"))


def fetch_board() -> dict:
    """Return one snapshot for all Monitor clients, including on provider failure."""
    global _cached, _expires_at
    with _lock:
        if _cached is not None and monotonic() < _expires_at:
            return _cached

        quotes = {}
        for url in BOARDS:
            try:
                for symbol, quote in _download_board(url).items():
                    quotes.setdefault(symbol, quote)
            except (requests.RequestException, ValueError) as exc:
                _log.warning("Vietstock board request failed for %s: %s", url, exc)

        _cached = {
            "source": "vietstock",
            "fetched_at": datetime.now(timezone.utc).isoformat() if quotes else None,
            "quotes": quotes,
        }
        _expires_at = monotonic() + CACHE_SECONDS
        return _cached
