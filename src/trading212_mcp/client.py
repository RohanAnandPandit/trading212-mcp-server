"""Trading 212 API client: one validated HTTP boundary for all endpoints."""

import base64
import json
import re
import time
from collections.abc import Callable, Mapping
from email.utils import parsedate_to_datetime
from typing import Literal, TypeVar
from urllib.parse import unquote, urlsplit

import httpx
from hishel import Headers, Request, Response
from pydantic import TypeAdapter, ValidationError

from .cache import ResponseCache
from .errors import (
    AuthenticationError,
    InvalidResponseError,
    MutationOutcomeUnknownError,
    RateLimitError,
    RequestError,
    UpstreamError,
)
from .models import (
    AccountBucketInstrumentsDetailedResponse,
    AccountBucketResultResponse,
    AccountSummary,
    Cash,
    DuplicateBucketRequest,
    EnqueuedReportResponse,
    Exchange,
    LimitRequest,
    MarketRequest,
    Order,
    PaginatedResponseHistoricalOrder,
    PaginatedResponseHistoryDividendItem,
    PaginatedResponseHistoryTransactionItem,
    PieRequest,
    Position,
    PublicReportRequest,
    ReportDataIncluded,
    ReportResponse,
    StopLimitRequest,
    StopRequest,
    TradeableInstrument,
)
from .models.orders import OrderAcknowledgement
from .settings import Settings

T = TypeVar("T")
ERROR_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")


def parse_response(schema: type[T], body: bytes) -> T:
    try:
        data = json.loads(body) if body else None
    except ValueError:
        raise InvalidResponseError("Trading 212 returned invalid JSON.") from None
    try:
        return TypeAdapter(schema).validate_python(data)
    except ValidationError:
        raise InvalidResponseError(
            "Trading 212 returned an unexpected response format."
        ) from None


class Trading212Client:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        version: str = "v0",
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not re.fullmatch(r"v[0-9]+", version):
            raise ValueError("Invalid API version")
        self.base_url = f"https://{settings.environment}.trading212.com/api/{version}"
        self.version = version
        self._read_only = settings.read_only
        key = settings.api_key.get_secret_value()
        secret = settings.api_secret.get_secret_value() if settings.api_secret else None
        authorization = (
            ("Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode())
            if secret
            else key
        )
        self.cache = ResponseCache(settings, self.base_url, authorization)
        self.http = httpx.Client(
            headers={
                "Authorization": authorization,
                "Content-Type": "application/json",
            },
            timeout=httpx.Timeout(10, connect=5),
            follow_redirects=False,
            transport=transport,
            trust_env=False,
        )
        self._sleep = sleep
        self._monotonic = monotonic

    def close(self) -> None:
        try:
            self.cache.close()
        finally:
            self.http.close()

    def __enter__(self) -> "Trading212Client":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _normalise_path(self, path: str) -> str:
        parsed = urlsplit(path)
        decoded = unquote(parsed.path)
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or not path.startswith("/")
            or "\\" in decoded
            or any(part in ("..", ".") for part in decoded.split("/"))
            or any(ord(char) < 32 for char in path)
        ):
            raise RequestError("Invalid API path.")
        if parsed.path.startswith("/api/"):
            prefix = f"/api/{self.version}/"
            if not parsed.path.startswith(prefix):
                raise RequestError("API path uses a different version.")
            path = path[len(prefix) - 1 :]
        if not path.startswith("/equity/"):
            raise RequestError("Invalid API endpoint.")
        return path

    @staticmethod
    def _retry_delay(response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("retry-after")
        if retry_after:
            try:
                return max(0, float(retry_after))
            except ValueError:
                try:
                    return max(
                        0, parsedate_to_datetime(retry_after).timestamp() - time.time()
                    )
                except (ValueError, TypeError, OverflowError):
                    pass
        reset = response.headers.get("x-ratelimit-reset")
        if reset:
            try:
                return max(0, float(reset) - time.time())
            except ValueError:
                pass
        return float(2**attempt)

    @staticmethod
    def _error_code(response: httpx.Response) -> str | None:
        """Return an upstream error code such as an order rejection reason.

        The public schema does not define error bodies, so this is best effort.
        Only a short identifier-like ``code`` is surfaced; free text (for example
        ``clarification``) and the rest of the body never reach callers.
        """
        try:
            body = json.loads(response.content[:4096])
        except (ValueError, UnicodeError):
            return None
        code = body.get("code") if isinstance(body, dict) else None
        if isinstance(code, str) and ERROR_CODE.fullmatch(code):
            return code
        return None

    def _send(self, request: Request, payload: dict[str, object] | None) -> Response:
        deadline = self._monotonic() + 30
        for attempt in range(3):
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise UpstreamError("Trading 212 request timed out.")
            try:
                # Cookies are unnecessary for API-key authentication.
                self.http.cookies.clear()
                response = self.http.request(
                    request.method,
                    request.url,
                    json=payload,
                    timeout=httpx.Timeout(
                        min(10, remaining), connect=min(5, remaining)
                    ),
                )
            except httpx.TransportError:
                if request.method != "GET":
                    raise MutationOutcomeUnknownError() from None
                if attempt == 2:
                    raise UpstreamError("Trading 212 connection failed.") from None
                delay = float(2**attempt)
            else:
                status = response.status_code
                if status in (401, 403):
                    raise AuthenticationError(
                        "Trading 212 authentication or permission denied."
                    )
                if 200 <= status < 300:
                    return Response(
                        status_code=status,
                        headers=Headers(
                            {
                                "content-type": "application/json",
                                "x-trading212-retrieved-at": str(time.time()),
                            }
                        ),
                        stream=iter([response.content]),
                    )
                if request.method != "GET" and (status == 408 or status >= 500):
                    raise MutationOutcomeUnknownError()
                if (
                    status not in (429, 500, 502, 503, 504)
                    or request.method != "GET"
                    or attempt == 2
                ):
                    if status == 429:
                        raise RateLimitError(
                            "Trading 212 rate limit reached; retry later."
                        )
                    code = self._error_code(response) if status < 500 else None
                    raise UpstreamError(
                        f"Trading 212 request failed (HTTP {status}"
                        + (f", code {code}" if code else "")
                        + ")."
                    )
                delay = self._retry_delay(response, attempt)
            if delay >= deadline - self._monotonic():
                raise RateLimitError(
                    "Trading 212 retry exceeds the request budget; retry later."
                )
            self._sleep(delay)
        raise UpstreamError("Trading 212 request failed.")

    def _make_request(
        self,
        method: Literal["GET", "POST", "DELETE"],
        url: str,
        *,
        response_schema: type[T],
        params: Mapping[str, int | str] | None = None,
        payload: dict[str, object] | None = None,
    ) -> T:
        if self._read_only and method != "GET":
            raise RequestError("Mutations are disabled in read-only mode.")
        path = self._normalise_path(url)
        target = httpx.URL(self.base_url + path)
        if params:
            target = target.copy_merge_params(params)
        try:
            return self.cache.request(
                method,
                str(target),
                lambda request: self._send(request, payload),
                lambda body: parse_response(response_schema, body),
            )
        except InvalidResponseError:
            if method != "GET":
                raise MutationOutcomeUnknownError() from None
            raise

    def get_account_summary(self) -> AccountSummary:
        """Fetch the account summary."""
        return self._make_request(
            "GET", "/equity/account/summary", response_schema=AccountSummary
        )

    def get_account_cash(self) -> Cash:
        """Fetch account cash from the account summary endpoint."""
        account_summary = self.get_account_summary()
        return account_summary.cash or Cash()

    def get_account_positions(self) -> list[Position]:
        """Fetch all open positions."""
        return self._make_request(
            "GET", "/equity/positions", response_schema=list[Position]
        )

    def get_positions(self, ticker: str | None = None) -> list[Position]:
        """Fetch positions, optionally filtered by ticker."""
        if ticker is not None and not ticker.strip():
            raise RequestError("Ticker must not be blank.")
        params = {"ticker": ticker} if ticker is not None else None
        positions = self._make_request(
            "GET", "/equity/positions", params=params, response_schema=list[Position]
        )
        if ticker is None:
            return positions
        # Verify the upstream filter before returning any position to the caller.
        return [
            position
            for position in positions
            if position.instrument is not None and position.instrument.ticker == ticker
        ]

    def get_position_by_ticker(self, ticker: str) -> Position:
        """Fetch a single open position by ticker via the current filter API."""
        positions = self.get_positions(ticker=ticker)
        if not positions:
            raise RequestError("No open position found for that ticker.")
        return positions[0]

    def get_account_position_by_ticker(self, ticker: str) -> Position:
        """Deprecated alias for fetching a single position by ticker."""
        return self.get_position_by_ticker(ticker)

    def search_position_by_ticker(self, ticker: str) -> Position:
        """Deprecated alias for fetching a single position by ticker."""
        return self.get_position_by_ticker(ticker)

    @staticmethod
    def _history_params(
        cursor: int | str | None,
        limit: int,
        *,
        ticker: str | None = None,
        time_from: str | None = None,
    ) -> dict[str, int | str]:
        params: dict[str, int | str] = {"limit": min(50, max(1, limit))}
        if cursor is not None:
            params["cursor"] = cursor
        if ticker is not None:
            params["ticker"] = ticker
        if time_from is not None:
            params["time"] = time_from
        return params

    def _history_page(
        self,
        endpoint: str,
        schema: type[T],
        params: dict[str, int | str],
        next_page_path: str | None,
    ) -> T:
        """Fetch one history page, from filters or from a returned nextPagePath."""
        if next_page_path is None:
            return self._make_request(
                "GET", endpoint, params=params, response_schema=schema
            )
        if set(params) - {"limit"}:
            raise RequestError(
                "Pass next_page_path on its own; it already carries the cursor "
                "and filters."
            )
        # Follow the upstream path verbatim so its cursor, filters and limit stay
        # consistent, but only within the history endpoint that was asked for.
        if urlsplit(self._normalise_path(next_page_path)).path != endpoint:
            raise RequestError("next_page_path belongs to a different endpoint.")
        return self._make_request("GET", next_page_path, response_schema=schema)

    def get_dividends(
        self,
        cursor: int | None = None,
        ticker: str | None = None,
        limit: int = 20,
        next_page_path: str | None = None,
    ) -> PaginatedResponseHistoryDividendItem:
        """Fetch dividend history with optional pagination."""
        return self._history_page(
            "/equity/history/dividends",
            PaginatedResponseHistoryDividendItem,
            self._history_params(cursor, limit, ticker=ticker),
            next_page_path,
        )

    def get_orders(self) -> list[Order]:
        """Fetch current orders."""
        return self._make_request("GET", "/equity/orders", response_schema=list[Order])

    def get_order_by_id(self, order_id: int) -> Order:
        """Fetch a specific order by ID."""
        return self._make_request(
            "GET", f"/equity/orders/{order_id}", response_schema=Order
        )

    def get_pies(self) -> list[AccountBucketResultResponse]:
        """Fetch all pies."""
        return self._make_request(
            "GET", "/equity/pies", response_schema=list[AccountBucketResultResponse]
        )

    def get_pie_by_id(self, pie_id: int) -> AccountBucketInstrumentsDetailedResponse:
        """Fetch a specific pie by ID."""
        return self._make_request(
            "GET",
            f"/equity/pies/{pie_id}",
            response_schema=AccountBucketInstrumentsDetailedResponse,
        )

    def create_pie(
        self, pie_data: PieRequest
    ) -> AccountBucketInstrumentsDetailedResponse:
        """Create a new pie."""
        return self._make_request(
            "POST",
            "/equity/pies",
            payload=pie_data.model_dump(mode="json", exclude_none=True),
            response_schema=AccountBucketInstrumentsDetailedResponse,
        )

    def update_pie(
        self, pie_id: int, pie_data: PieRequest
    ) -> AccountBucketInstrumentsDetailedResponse:
        """Update a specific pie by ID."""
        return self._make_request(
            "POST",
            f"/equity/pies/{pie_id}",
            payload=pie_data.model_dump(mode="json", exclude_none=True),
            response_schema=AccountBucketInstrumentsDetailedResponse,
        )

    def duplicate_pie(
        self,
        pie_id: int,
        duplicate_bucket_request: DuplicateBucketRequest,
    ) -> AccountBucketInstrumentsDetailedResponse:
        """Duplicate a pie."""
        return self._make_request(
            "POST",
            f"/equity/pies/{pie_id}/duplicate",
            payload=duplicate_bucket_request.model_dump(mode="json", exclude_none=True),
            response_schema=AccountBucketInstrumentsDetailedResponse,
        )

    def delete_pie(self, pie_id: int) -> None:
        """Delete a pie."""
        self._make_request("DELETE", f"/equity/pies/{pie_id}", response_schema=object)

    def get_historical_order_data(
        self,
        cursor: int | None = None,
        ticker: str | None = None,
        limit: int = 20,
        next_page_path: str | None = None,
    ) -> PaginatedResponseHistoricalOrder:
        """Fetch historical order data with pagination."""
        return self._history_page(
            "/equity/history/orders",
            PaginatedResponseHistoricalOrder,
            self._history_params(cursor, limit, ticker=ticker),
            next_page_path,
        )

    def get_history_transactions(
        self,
        cursor: str | None = None,
        time_from: str | None = None,
        limit: int = 20,
        next_page_path: str | None = None,
    ) -> PaginatedResponseHistoryTransactionItem:
        """Fetch movements to and from the account."""
        return self._history_page(
            "/equity/history/transactions",
            PaginatedResponseHistoryTransactionItem,
            self._history_params(cursor, limit, time_from=time_from),
            next_page_path,
        )

    def get_instruments(self) -> list[TradeableInstrument]:
        """Fetch all tradeable instruments."""
        return self._make_request(
            "GET",
            "/equity/metadata/instruments",
            response_schema=list[TradeableInstrument],
        )

    def get_exchanges(self) -> list[Exchange]:
        """Fetch all exchanges and their working schedules."""
        return self._make_request(
            "GET", "/equity/metadata/exchanges", response_schema=list[Exchange]
        )

    def place_market_order(self, order_data: MarketRequest) -> Order:
        """Place a market order."""
        return self._make_request(
            "POST",
            "/equity/orders/market",
            payload=order_data.model_dump(mode="json", exclude_none=True),
            response_schema=OrderAcknowledgement,
        )

    def place_limit_order(self, order_data: LimitRequest) -> Order:
        """Place a limit order."""
        return self._make_request(
            "POST",
            "/equity/orders/limit",
            payload=order_data.model_dump(mode="json", exclude_none=True),
            response_schema=OrderAcknowledgement,
        )

    def place_stop_order(self, order_data: StopRequest) -> Order:
        """Place a stop order."""
        return self._make_request(
            "POST",
            "/equity/orders/stop",
            payload=order_data.model_dump(mode="json", exclude_none=True),
            response_schema=OrderAcknowledgement,
        )

    def place_stop_limit_order(self, order_data: StopLimitRequest) -> Order:
        """Place a stop-limit order."""
        return self._make_request(
            "POST",
            "/equity/orders/stop_limit",
            payload=order_data.model_dump(mode="json", exclude_none=True),
            response_schema=OrderAcknowledgement,
        )

    def cancel_order(self, order_id: int) -> None:
        """Cancel an existing order."""
        self._make_request(
            "DELETE", f"/equity/orders/{order_id}", response_schema=object
        )

    def get_reports(self) -> list[ReportResponse]:
        """Get account export reports."""
        return self._make_request(
            "GET", "/equity/history/exports", response_schema=list[ReportResponse]
        )

    def request_export(
        self,
        data_included: ReportDataIncluded | None = None,
        time_from: str | None = None,
        time_to: str | None = None,
    ) -> EnqueuedReportResponse:
        """Request a CSV export of the account history."""
        validated = PublicReportRequest.model_validate(
            {
                "dataIncluded": data_included or ReportDataIncluded(),
                "timeFrom": time_from,
                "timeTo": time_to,
            }
        )
        data_included = validated.dataIncluded or ReportDataIncluded()
        payload: dict[str, object] = {
            "dataIncluded": data_included.model_dump(mode="json", exclude_none=True),
        }
        if time_from:
            payload["timeFrom"] = time_from
        if time_to:
            payload["timeTo"] = time_to

        return self._make_request(
            "POST",
            "/equity/history/exports",
            payload=payload,
            response_schema=EnqueuedReportResponse,
        )
