"""Endpoint contracts: methods, paths, parameters, and serialized bodies."""

import json
from unittest.mock import patch

import httpx
import pytest
from pydantic import TypeAdapter, ValidationError

from trading212_mcp.client import Trading212Client
from trading212_mcp.errors import (
    AuthenticationError,
    InvalidResponseError,
    RateLimitError,
    RequestError,
    UpstreamError,
)
from trading212_mcp.models import (
    DuplicateBucketRequest,
    HistoryTransactionItem,
    LimitRequest,
    MarketRequest,
    Order,
    PieRequest,
    StopLimitRequest,
    StopRequest,
)

ORDER = {"ticker": "AAPL_US_EQ", "quantity": -1, "timeValidity": "DAY"}
CASES = [
    ("get_account_summary", (), "GET", "/equity/account/summary", {"currency": "GBP"}),
    (
        "get_account_cash",
        (),
        "GET",
        "/equity/account/summary",
        {"cash": {"availableToTrade": 12}},
    ),
    ("get_account_positions", (), "GET", "/equity/positions", []),
    ("get_positions", ("AAPL_US_EQ",), "GET", "/equity/positions", []),
    (
        "get_position_by_ticker",
        ("AAPL_US_EQ",),
        "GET",
        "/equity/positions",
        [{"quantity": 2, "instrument": {"ticker": "AAPL_US_EQ"}}],
    ),
    (
        "get_account_position_by_ticker",
        ("AAPL_US_EQ",),
        "GET",
        "/equity/positions",
        [{"quantity": 2, "instrument": {"ticker": "AAPL_US_EQ"}}],
    ),
    (
        "search_position_by_ticker",
        ("AAPL_US_EQ",),
        "GET",
        "/equity/positions",
        [{"quantity": 2, "instrument": {"ticker": "AAPL_US_EQ"}}],
    ),
    (
        "get_dividends",
        (100, "AAPL_US_EQ", 500),
        "GET",
        "/equity/history/dividends",
        {"items": [], "nextPagePath": "/api/v0/equity/history/dividends?cursor=200"},
    ),
    ("get_orders", (), "GET", "/equity/orders", []),
    ("get_order_by_id", (12,), "GET", "/equity/orders/12", {"id": 12}),
    ("get_pies", (), "GET", "/equity/pies", []),
    ("get_pie_by_id", (12,), "GET", "/equity/pies/12", {}),
    (
        "create_pie",
        (PieRequest(name="Test", instrumentShares={"AAPL_US_EQ": 1}),),
        "POST",
        "/equity/pies",
        {},
    ),
    ("update_pie", (12, PieRequest()), "POST", "/equity/pies/12", {}),
    (
        "duplicate_pie",
        (12, DuplicateBucketRequest(name="Copy")),
        "POST",
        "/equity/pies/12/duplicate",
        {},
    ),
    ("delete_pie", (12,), "DELETE", "/equity/pies/12", None),
    (
        "get_historical_order_data",
        (100, "AAPL_US_EQ", 50),
        "GET",
        "/equity/history/orders",
        {"items": []},
    ),
    (
        "get_history_transactions",
        ("abc", "2025-01-01T00:00:00Z", 20),
        "GET",
        "/equity/history/transactions",
        {"items": []},
    ),
    (
        "get_instruments",
        (),
        "GET",
        "/equity/metadata/instruments",
        [{"ticker": "AAPL_US_EQ", "name": "Apple"}],
    ),
    (
        "get_exchanges",
        (),
        "GET",
        "/equity/metadata/exchanges",
        [{"id": 1, "name": "Test", "workingSchedules": []}],
    ),
    (
        "place_market_order",
        (MarketRequest(ticker="AAPL_US_EQ", quantity=-1),),
        "POST",
        "/equity/orders/market",
        {"id": 1},
    ),
    (
        "place_limit_order",
        (LimitRequest(**ORDER, limitPrice=10),),
        "POST",
        "/equity/orders/limit",
        {"id": 1},
    ),
    (
        "place_stop_order",
        (StopRequest(**ORDER, stopPrice=10),),
        "POST",
        "/equity/orders/stop",
        {"id": 1},
    ),
    (
        "place_stop_limit_order",
        (StopLimitRequest(**ORDER, stopPrice=10, limitPrice=9),),
        "POST",
        "/equity/orders/stop_limit",
        {"id": 1},
    ),
    ("cancel_order", (12,), "DELETE", "/equity/orders/12", None),
    ("get_reports", (), "GET", "/equity/history/exports", []),
    ("request_export", (), "POST", "/equity/history/exports", {"reportId": 1}),
]


@pytest.mark.parametrize(
    ("method", "args"),
    [(method, args) for method, args, verb, _, _ in CASES if verb != "GET"],
)
def test_read_only_client_rejects_mutations_before_cache(
    settings, monkeypatch, method, args
):
    def unexpected_request(*args, **kwargs):
        pytest.fail("A read-only mutation must stop before reaching the cache")

    with Trading212Client(settings.model_copy(update={"read_only": True})) as client:
        monkeypatch.setattr(client.cache, "request", unexpected_request)
        with pytest.raises(RequestError, match="disabled in read-only mode"):
            getattr(client, method)(*args)


@pytest.mark.parametrize("method,args,verb,path,response", CASES)
def test_endpoint(settings, method, args, verb, path, response):
    calls = []

    def respond(req):
        calls.append(req)
        return (
            httpx.Response(204)
            if response is None
            else httpx.Response(200, json=response)
        )

    with Trading212Client(settings, transport=httpx.MockTransport(respond)) as c:
        result = getattr(c, method)(*args)
    req = calls[0]
    assert req.method == verb and req.url.path == "/api/v0" + path
    assert len(calls) == 1
    if method in (
        "get_positions",
        "get_position_by_ticker",
        "get_account_position_by_ticker",
        "search_position_by_ticker",
    ):
        assert req.url.params["ticker"] == "AAPL_US_EQ"
    if method == "get_dividends":
        assert req.url.params == httpx.QueryParams(
            cursor=100, ticker="AAPL_US_EQ", limit=50
        )
        assert result.nextPagePath.endswith("cursor=200")
    if method.startswith("place_"):
        import json

        assert json.loads(req.content) == args[0].model_dump(
            mode="json", exclude_none=True
        )
    if method == "request_export":
        import json

        assert json.loads(req.content) == {
            "dataIncluded": {
                "includeDividends": True,
                "includeInterest": True,
                "includeOrders": True,
                "includeTransactions": True,
            }
        }


@pytest.mark.parametrize(
    "status,error",
    [
        (401, AuthenticationError),
        (403, AuthenticationError),
        (429, RateLimitError),
        (500, UpstreamError),
        (302, UpstreamError),
        (400, UpstreamError),
    ],
)
def test_errors_and_retry_limit(settings, status, error):
    calls = []
    sleeps = []

    def respond(req):
        calls.append(req)
        return httpx.Response(
            status,
            headers={"location": "https://evil.invalid/"},
            text="synthetic-account-private-data",
        )

    with Trading212Client(
        settings, transport=httpx.MockTransport(respond), sleep=sleeps.append
    ) as c:
        with pytest.raises(error) as exc:
            c.get_orders()
    assert "synthetic-account-private-data" not in str(exc.value)
    assert len(calls) == (3 if status in (429, 500) else 1)


def test_retry_then_success_and_reset_budget(settings):
    calls = []
    sleeps = []

    def respond(req):
        calls.append(req)
        return httpx.Response(
            503 if len(calls) < 3 else 200, headers={"retry-after": "2"}, json=[]
        )

    with Trading212Client(
        settings, transport=httpx.MockTransport(respond), sleep=sleeps.append
    ) as c:
        assert c.get_orders() == []
    assert sleeps == [2, 2]
    with Trading212Client(
        settings.model_copy(update={"account_ttl": 0}),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(429, headers={"retry-after": "60"})
        ),
        sleep=sleeps.append,
    ) as c:
        with pytest.raises(RateLimitError):
            c.get_orders()
    assert sleeps == [2, 2]


def test_invalid_json_and_missing_position(settings):
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text="not-json")),
    ) as c:
        with pytest.raises(InvalidResponseError):
            c.get_orders()
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=[])),
    ) as c:
        with pytest.raises(RequestError, match="No open position"):
            c.get_position_by_ticker("AAPL_US_EQ")


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.invalid/",
        "//evil.invalid/",
        "/equity/../secret",
        "/equity/%2e%2e/secret",
        "/api/v1/equity/orders",
        "/equity/a\\b",
        "/equity/orders#fragment",
        "/equity/orders\n",
        "/other",
    ],
)
def test_rejects_unsafe_paths(settings, path):
    with Trading212Client(settings) as c:
        with pytest.raises(RequestError):
            c._make_request("GET", path, response_schema=object)


def test_pagination_path_and_auth(settings):
    calls = []
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(
            lambda req: calls.append(req) or httpx.Response(200, json={})
        ),
    ) as c:
        c._make_request(
            "GET",
            "/api/v0/equity/history/orders?cursor=123&limit=2",
            response_schema=object,
        )
    assert calls[0].url.params["cursor"] == "123"
    assert calls[0].headers["Authorization"].startswith("Basic ")
    with Trading212Client(
        settings.model_copy(update={"api_secret": None}),
        transport=httpx.MockTransport(
            lambda req: calls.append(req) or httpx.Response(200, json={})
        ),
    ) as c:
        c._make_request("GET", "/equity/orders", response_schema=object)
    assert calls[1].headers["Authorization"] == "synthetic-key"


@pytest.mark.parametrize("quantity", [0, float("nan"), float("inf"), float("-inf")])
def test_invalid_quantity(quantity):
    with pytest.raises(ValidationError):
        MarketRequest(ticker="AAPL_US_EQ", quantity=quantity)


@pytest.mark.parametrize("price", [0, -1, float("nan"), float("inf")])
def test_invalid_price(price):
    with pytest.raises(ValidationError):
        LimitRequest(**ORDER, limitPrice=price)


def test_invalid_ticker_and_export_dates(settings):
    with pytest.raises(ValidationError):
        MarketRequest(ticker="", quantity=1)
    with Trading212Client(settings) as c:
        with pytest.raises(ValidationError):
            c.request_export(time_from="not a date")
        with pytest.raises(ValidationError):
            c.request_export(
                time_from="2025-02-01T00:00:00Z", time_to="2025-01-01T00:00:00Z"
            )
        with pytest.raises(ValidationError):
            c.request_export(time_from="2025-01-01")


def test_current_upstream_enum_values():
    free_cash = HistoryTransactionItem(type="INTEREST_ON_FREE_CASH")
    lending = HistoryTransactionItem(type="LENDING_INTEREST")
    autoinvest = Order(initiatedFrom="INSTRUMENT_AUTOINVEST")
    assert free_cash.type.value == "INTEREST_ON_FREE_CASH"
    assert lending.type.value == "LENDING_INTEREST"
    assert autoinvest.initiatedFrom.value == "INSTRUMENT_AUTOINVEST"


def test_wrong_response_shape_is_typed_error(settings):
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})),
    ) as c:
        with pytest.raises(InvalidResponseError):
            c.get_orders()


def test_export_dates_serialization(settings):
    calls = []
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(
            lambda req: calls.append(req) or httpx.Response(200, json={"reportId": 1})
        ),
    ) as c:
        c.request_export(
            time_from="2025-01-01T00:00:00Z", time_to="2025-02-01T00:00:00Z"
        )
    import json

    assert json.loads(calls[0].content)["timeTo"] == "2025-02-01T00:00:00Z"


def test_tax_fields_survive_history_response(settings):
    data = {
        "items": [
            {
                "fill": {
                    "walletImpact": {
                        "taxes": [
                            {
                                "chargedAt": "2026-10-23T10:00:00Z",
                                "currency": "GBP",
                                "name": "STAMP_DUTY",
                                "quantity": 1.2,
                            }
                        ]
                    }
                }
            }
        ],
        "nextPagePath": None,
    }
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=data)),
    ) as client:
        tax = client.get_historical_order_data().items[0].fill.walletImpact.taxes[0]
        assert tax.currency == "GBP"
        assert tax.chargedAt.isoformat() == "2026-10-23T10:00:00+00:00"


def test_export_response_allows_nested_additions_but_requests_stay_strict(settings):
    from trading212_mcp.models import ReportDataIncluded

    data = [
        {"reportId": 1, "dataIncluded": {"includeOrders": True, "futureFlag": True}}
    ]
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=data)),
    ) as client:
        assert client.get_reports()[0].dataIncluded.includeOrders is True
    with pytest.raises(ValidationError):
        ReportDataIncluded.model_validate({"futureFlag": True})


def test_unknown_response_enum_values_do_not_reject_responses(settings):
    from trading212_mcp.models import OrderStatusEnum, OrderTypeEnum

    orders = [
        {"id": 1, "status": "FILLED", "type": "LIMIT"},
        {"id": 2, "status": "FUTURE_STATUS", "type": "FUTURE_TYPE"},
    ]
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=orders)),
    ) as client:
        known, unknown = client.get_orders()
    assert known.status is OrderStatusEnum.FILLED
    assert known.type is OrderTypeEnum.LIMIT
    assert type(unknown.status) is str
    assert unknown.status == "FUTURE_STATUS"
    assert unknown.type == "FUTURE_TYPE"


def test_exchanges_tolerate_fields_the_schema_does_not_require(settings):
    data = [
        {"id": 1, "name": "Partial"},
        {"workingSchedules": [{"timeEvents": [{"type": "FUTURE_EVENT"}]}]},
    ]
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=data)),
    ) as client:
        partial, sparse = client.get_exchanges()
    assert partial.workingSchedules is None
    assert sparse.workingSchedules[0].timeEvents[0].type == "FUTURE_EVENT"


def test_request_enums_stay_strict():
    from trading212_mcp.models import LimitRequest

    with pytest.raises(ValidationError):
        LimitRequest.model_validate(
            {
                "ticker": "AAPL_US_EQ",
                "quantity": 1,
                "limitPrice": 1,
                "timeValidity": "FUTURE_VALIDITY",
            }
        )


@pytest.mark.parametrize(
    "method,bad,good",
    [
        ("get_orders", {}, []),
        (
            "get_historical_order_data",
            {"items": [{}], "nextPagePath": 123},
            {"items": []},
        ),
        ("get_exchanges", [{"workingSchedules": "daily"}], []),
    ],
)
def test_invalid_response_is_not_cached(settings, method, bad, good):
    calls = []

    def respond(req):
        calls.append(req)
        return httpx.Response(200, json=bad if len(calls) == 1 else good)

    with Trading212Client(settings, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(InvalidResponseError):
            getattr(client, method)()
        recovered = getattr(client, method)()
        assert getattr(client, method)() == recovered
    assert len(calls) == 2


def test_cached_and_fresh_responses_are_parsed_once_per_call(settings):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=[{"id": 12}])

    with (
        Trading212Client(settings, transport=httpx.MockTransport(respond)) as client,
        patch("trading212_mcp.client.json", wraps=json) as decoder,
        patch.object(
            TypeAdapter,
            "validate_python",
            autospec=True,
            side_effect=TypeAdapter.validate_python,
        ) as validator,
    ):
        assert client.get_orders() == [Order(id=12)]
        assert decoder.loads.call_count == validator.call_count == 1
        assert client.get_orders() == [Order(id=12)]
        assert decoder.loads.call_count == validator.call_count == 2
    assert len(requests) == 1


@pytest.mark.parametrize(
    "method,next_page_path",
    [
        (
            "get_historical_order_data",
            "/api/v0/equity/history/orders?limit=5&ticker=AAPL_US_EQ&cursor=99",
        ),
        ("get_dividends", "/api/v0/equity/history/dividends?limit=5&cursor=99"),
        (
            "get_history_transactions",
            "/api/v0/equity/history/transactions?limit=5"
            "&time=2026-01-01T00%3A00%3A00Z&cursor=abc",
        ),
    ],
)
def test_next_page_path_is_followed_verbatim(settings, method, next_page_path):
    calls = []
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(
            lambda req: (
                calls.append(req)
                or httpx.Response(200, json={"items": [], "nextPagePath": None})
            )
        ),
    ) as client:
        page = getattr(client, method)(next_page_path=next_page_path)
    assert page.nextPagePath is None
    assert calls[0].url.raw_path.decode() == next_page_path


@pytest.mark.parametrize(
    "kwargs",
    [
        # Another endpoint, even a readable one, is not a history page.
        {"next_page_path": "/api/v0/equity/positions?cursor=1"},
        {"next_page_path": "/api/v0/equity/history/dividends?cursor=1"},
        {"next_page_path": "/api/v1/equity/history/orders?cursor=1"},
        {"next_page_path": "https://example.com/api/v0/equity/history/orders"},
        {"next_page_path": "/api/v0/equity/history/orders/../../orders"},
        # The path already carries the cursor and filters.
        {"next_page_path": "/api/v0/equity/history/orders?cursor=1", "cursor": 2},
        {"next_page_path": "/api/v0/equity/history/orders", "ticker": "AAPL_US_EQ"},
    ],
)
def test_next_page_path_is_validated(settings, kwargs):
    calls = []
    with Trading212Client(
        settings,
        transport=httpx.MockTransport(lambda req: calls.append(req)),
    ) as client:
        with pytest.raises(RequestError):
            client.get_historical_order_data(**kwargs)
    assert calls == []
