from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as backend_app


class Response:
    ok = True
    status_code = 200

    def json(self):
        return {
            "candles": [
                {
                    "start": "1700000000",
                    "open": "100",
                    "high": "105",
                    "low": "99",
                    "close": "104",
                }
            ]
        }


class Session:
    def __init__(self):
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return Response()


def test_market_candles_route_uses_advanced_trade_granularity(monkeypatch):
    session = Session()
    monkeypatch.setattr(backend_app, "_coinbase_http", lambda: session)
    monkeypatch.setattr(backend_app, "_MARKET_CANDLE_CACHE", {})
    monkeypatch.setattr(backend_app.time, "time", lambda: 1700007200)

    with backend_app.app.test_request_context(
        "/api/market/candles/BTC-USD?timeframe=4h&limit=200"
    ):
        response = backend_app.get_market_candles("BTC-USD")

    assert response.status_code == 200
    assert response.get_json()["granularity_seconds"] == 14400
    assert session.calls[0][0].endswith("/products/BTC-USD/candles")
    assert session.calls[0][1]["params"] == {
        "granularity": "FOUR_HOUR",
        "start": str(1700007200 - 14400 * 200),
        "end": "1700007200",
    }


def test_repeated_asks_reach_coinbase_once(monkeypatch):
    session = Session()
    monkeypatch.setattr(backend_app, "_coinbase_http", lambda: session)
    monkeypatch.setattr(backend_app, "_MARKET_CANDLE_CACHE", {})
    for _ in range(3):
        with backend_app.app.test_request_context(
            "/api/market/candles/ETH-USD?timeframe=1h"
        ):
            assert backend_app.get_market_candles("ETH-USD").get_json()["candles"]
    assert len(session.calls) == 1


def test_market_candles_route_rejects_non_usd_products():
    with backend_app.app.test_request_context("/api/market/candles/BTC-EUR"):
        response = backend_app.app.make_response(
            backend_app.get_market_candles("BTC-EUR")
        )

    assert response.status_code == 400
