"""Compatibility checks through real MCP protocol sessions, with a mock API."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError

from trading212_mcp.cache import META_KEY
from trading212_mcp.client import Trading212Client
from trading212_mcp.server import create_server

BASELINE = json.loads((Path(__file__).parent / "fixtures/mcp_v1.json").read_text())


@pytest.fixture
def call_order_tool(settings):
    def call(name, arguments, respond):
        requests = []

        def record(request):
            requests.append(request)
            return respond(request)

        def factory(config):
            return Trading212Client(config, transport=httpx.MockTransport(record))

        async def run():
            async with Client(create_server(settings, factory)) as session:
                return await session.call_tool(name, arguments)

        return asyncio.run(run()), requests

    return call


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("place_market_order", {"quantity": True}),
        ("place_market_order", {"quantity": "1"}),
        ("place_market_order", {"quantity": 1, "dry_run": True}),
        ("place_market_order", {"quantity": 1, "extended_hours": "false"}),
        ("place_limit_order", {"quantity": 1, "limit_price": True}),
        ("cancel_order", {"order_id": True}),
        ("cancel_order", {"order_id": "1"}),
    ],
)
def test_invalid_order_tool_inputs_never_reach_api(call_order_tool, name, arguments):
    if name.startswith("place_"):
        arguments = {"ticker": "AAPL_US_EQ", **arguments}
    result, requests = call_order_tool(name, arguments, api_response)
    assert result.is_error
    assert requests == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.ReadTimeout("synthetic transport failure"),
        httpx.Response(408),
        httpx.Response(503),
        httpx.Response(200, content="invalid JSON"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"id": True}),
        httpx.Response(200, json={"id": 1, "createdAt": "invalid"}),
    ],
)
def test_ambiguous_order_outcome_is_reported_without_retry(call_order_tool, response):
    def respond(request):
        if isinstance(response, Exception):
            raise response
        return response

    result, requests = call_order_tool(
        "place_market_order", {"ticker": "AAPL_US_EQ", "quantity": 1}, respond
    )
    assert result.is_error
    assert "Do not retry automatically" in result.content[0].text
    assert "order history" in result.content[0].text
    assert [request.method for request in requests] == ["POST"]


@pytest.mark.parametrize("quantity", [1, -0.25])
def test_valid_order_quantities_reach_api(call_order_tool, quantity):
    result, requests = call_order_tool(
        "place_market_order",
        {"ticker": "AAPL_US_EQ", "quantity": quantity},
        api_response,
    )
    assert not result.is_error
    assert len(requests) == 1
    assert json.loads(requests[0].content)["quantity"] == quantity


def test_order_rejection_is_distinct_from_unknown_outcome(call_order_tool):
    result, requests = call_order_tool(
        "place_market_order",
        {"ticker": "AAPL_US_EQ", "quantity": 1},
        lambda request: httpx.Response(400, json={"code": "order-rejected"}),
    )
    assert result.is_error
    assert "order-rejected" in result.content[0].text
    assert "outcome may be unknown" not in result.content[0].text
    assert len(requests) == 1


def test_overlapping_sessions_keep_shared_client_alive(settings):
    clients = []

    def factory(settings):
        client = Trading212Client(settings, transport=httpx.MockTransport(api_response))
        clients.append(client)
        return client

    server = create_server(settings, factory)

    async def run():
        async with Client(server) as first:
            async with Client(server) as second:
                assert not (await first.call_tool("fetch_all_orders", {})).is_error
                assert not (await second.call_tool("fetch_all_orders", {})).is_error
                assert len(clients) == 1
            assert not clients[0].cache.closed
            assert not (await first.call_tool("fetch_all_orders", {})).is_error
            assert (await first.read_resource("trading212://orders")).contents
        assert clients[0].cache.closed
        async with Client(server) as restarted:
            assert not (await restarted.call_tool("fetch_all_orders", {})).is_error
            assert len(clients) == 2
        assert clients[1].cache.closed

    asyncio.run(run())


def api_response(req):
    path = req.url.path
    if path.endswith("/summary"):
        data = {"id": 1, "currency": "GBP", "cash": {"availableToTrade": 100}}
    elif path.endswith("/positions"):
        data = [{"quantity": 2, "instrument": {"ticker": "AAPL_US_EQ"}}]
    elif path.endswith("/instruments"):
        data = [{"ticker": "AAPL_US_EQ", "name": "Apple"}]
    elif path.endswith("/exchanges"):
        data = [{"id": 1, "name": "Test", "workingSchedules": []}]
    elif path.endswith("/exports"):
        data = [] if req.method == "GET" else {"reportId": 1}
    elif "/history/" in path:
        data = {"items": [], "nextPagePath": None}
    elif path.endswith(("/orders", "/pies")) and req.method == "GET":
        data = []
    else:
        data = {"id": 1}
    return (
        httpx.Response(204)
        if req.method == "DELETE"
        else httpx.Response(200, json=data)
    )


@pytest.mark.parametrize("from_env", [False, True])
def test_read_only_server_hides_and_rejects_write_tools(
    settings, monkeypatch, from_env
):
    write_tools = {
        "place_market_order",
        "place_limit_order",
        "place_stop_order",
        "place_stop_limit_order",
        "cancel_order",
        "create_pie",
        "update_pie",
        "duplicate_pie",
        "delete_pie",
        "request_csv_export",
    }
    requests = []

    def respond(request):
        requests.append(request)
        return api_response(request)

    def factory(config):
        assert config.read_only
        return Trading212Client(config, transport=httpx.MockTransport(respond))

    if from_env:
        monkeypatch.setenv("TRADING212_READ_ONLY", "true")
        monkeypatch.setenv("TRADING212_API_KEY", "synthetic-key")
        monkeypatch.setenv("TRADING212_CACHE_DIR", str(settings.cache_dir))
        config = None
    else:
        config = settings.model_copy(update={"read_only": True})

    async def run():
        async with Client(create_server(config, factory)) as session:
            tools = (await session.list_tools()).tools
            assert {tool.name for tool in tools} == (
                {tool["name"] for tool in BASELINE["tools"]} - write_tools
            )
            for name in sorted(write_tools):
                result = await session.call_tool(name, {})
                assert result.is_error
                assert "disabled in read-only mode" in result.content[0].text
            assert requests == []
            assert not (await session.call_tool("fetch_account_summary", {})).is_error
            assert (await session.read_resource("trading212://orders")).contents

    asyncio.run(run())
    assert [request.method for request in requests] == ["GET", "GET"]


@pytest.mark.parametrize(
    "entry",
    [
        "fetch_position_by_ticker",
        "fetch_open_position_by_ticker",
        "search_specific_position_by_ticker",
        "fetch_positions",
        "trading212://positions/",
        "trading212://account/positions/",
        "trading212://account/portfolio/",
    ],
)
@pytest.mark.parametrize("scenario", ["empty", "whitespace", "unrelated", "mixed"])
def test_position_lookup_checks_ticker(settings, entry, scenario):
    requests = []
    ticker = "AAPL_US_EQ"
    match = {"instrument": {"ticker": ticker}, "quantity": 2}
    rows = [{"instrument": {"ticker": "MSFT_US_EQ"}}, {"quantity": 1}]
    if scenario == "mixed":
        rows.append(match)

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=rows)

    def factory(config):
        return Trading212Client(config, transport=httpx.MockTransport(respond))

    async def run():
        blank = scenario in {"empty", "whitespace"}
        error = "Ticker must not be blank" if blank else "No open position found"
        async with Client(create_server(settings, factory)) as session:
            if entry.startswith("trading212://"):
                suffix = {"empty": "", "whitespace": "%20%09"}.get(scenario, ticker)
                if scenario != "mixed":
                    with pytest.raises(MCPError, match=error):
                        await session.read_resource(entry + suffix)
                    return
                result = await session.read_resource(entry + suffix)
                data = json.loads(result.contents[0].text)
            else:
                argument = {"empty": "", "whitespace": " \t"}.get(scenario, ticker)
                result = await session.call_tool(entry, {"ticker": argument})
                if blank or (scenario == "unrelated" and entry != "fetch_positions"):
                    assert result.is_error
                    assert error in result.content[0].text
                    return
                assert not result.is_error
                if entry == "fetch_positions":
                    assert [
                        json.loads(item.text)["instrument"]["ticker"]
                        for item in result.content
                    ] == ([ticker] if scenario == "mixed" else [])
                    return
                data = json.loads(result.content[0].text)
            assert data["instrument"]["ticker"] == ticker

    asyncio.run(run())
    assert [request.url.params.get("ticker") for request in requests] == (
        [] if scenario in {"empty", "whitespace"} else [ticker]
    )


def test_full_protocol_surface_and_lifecycle(settings):
    clients = []

    def factory(settings):
        c = Trading212Client(settings, transport=httpx.MockTransport(api_response))
        clients.append(c)
        return c

    server = create_server(settings, factory)
    assert clients == []

    async def run():
        async with Client(server) as session:
            tools = (await session.list_tools()).tools
            assert {t.name for t in tools} == {t["name"] for t in BASELINE["tools"]}
            values = {
                "ticker": "AAPL_US_EQ",
                "quantity": -1,
                "limit_price": 10,
                "stop_price": 10,
                "pie_id": 1,
                "order_id": 1,
                "name": "Test",
                "instrument_shares": {"AAPL_US_EQ": 1},
            }
            for tool in tools:
                args = {
                    key: values[key] for key in tool.input_schema.get("required", [])
                }
                result = await session.call_tool(tool.name, args)
                assert not result.is_error, (tool.name, result)
                assert META_KEY in result.meta
                assert tool.annotations is not None
                baseline = next(t for t in BASELINE["tools"] if t["name"] == tool.name)
                required = set(baseline["inputSchema"].get("required", []))
                assert set(tool.input_schema.get("required", [])) == required
                assert set(tool.input_schema["properties"]) == set(
                    baseline["inputSchema"]["properties"]
                )
            resources = (await session.list_resources()).resources
            assert {str(r.uri) for r in resources} == {
                r["uri"] for r in BASELINE["resources"]
            }
            for resource in resources:
                result = await session.read_resource(resource.uri)
                assert result.contents and META_KEY in result.contents[0].meta
            templates = (await session.list_resource_templates()).resource_templates
            assert {r.uri_template for r in templates} == {
                r["uriTemplate"] for r in BASELINE["templates"]
            }
            for template in templates:
                uri = (
                    template.uri_template.replace("{ticker}", "AAPL_US_EQ")
                    .replace("{order_id}", "1")
                    .replace("{pie_id}", "1")
                )
                result = await session.read_resource(uri)
                assert result.contents
            prompt = await session.get_prompt("analyse_trading212_data", {})
            assert "GBP" in prompt.messages[0].content.text
            first = await session.call_tool("fetch_account_summary", {})
            second = await session.call_tool("fetch_account_summary", {})
            assert first.structured_content == second.structured_content
            assert second.meta[META_KEY][0]["cacheHit"] is True
            invalid = await session.call_tool(
                "place_market_order", {"ticker": "AAPL_US_EQ", "quantity": 0}
            )
            assert invalid.is_error

    asyncio.run(run())
    assert clients[0].http.is_closed and clients[0].cache.closed


def test_prompt_failure_has_no_stdout_or_private_errors(settings, capsys):
    def factory(settings):
        return Trading212Client(
            settings,
            transport=httpx.MockTransport(
                lambda req: httpx.Response(401, text="SENSITIVE BODY")
            ),
        )

    async def run():
        async with Client(create_server(settings, factory)) as session:
            prompt = await session.get_prompt("analyse_trading212_data", {})
            assert "GBX" in prompt.messages[0].content.text
            result = await session.call_tool("fetch_account_summary", {})
            assert result.is_error
            assert "SENSITIVE BODY" not in str(result)

    asyncio.run(run())
    assert capsys.readouterr().out == ""
