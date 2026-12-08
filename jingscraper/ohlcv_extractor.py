"""TradingView OHLCV data extractor with reusable functions."""

import json
import time
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Any

import requests
from dotenv import dotenv_values
from websocket import create_connection, WebSocketTimeoutException, WebSocketConnectionClosedException

from .price import RealTimeData

logger = logging.getLogger(__name__)


class OHLCVExtractor(RealTimeData):
    """Custom OHLCV data extractor with reusable functions."""

    _auth_checked = False
    _cached_auth_token: Optional[str] = None

    def __init__(self, debug_mode: bool = False):
        # Avoid opening a WebSocket in the base initializer.
        self.request_header = {
            "Accept-Encoding": "gzip, deflate, br, zstd",
            "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
            "Cache-Control": "no-cache",
            "Connection": "Upgrade",
            "Host": "data.tradingview.com",
            "Origin": "https://www.tradingview.com",
            "Pragma": "no-cache",
            "Sec-WebSocket-Extensions": "permessage-deflate; client_max_window_bits",
            "Upgrade": "websocket",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 6.3; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/107.0.0.0 Safari/537.36"
            ),
        }
        self.ws_url = "wss://data.tradingview.com/socket.io/websocket?from=screener%2F"
        self.validate_url = (
            "https://scanner.tradingview.com/symbol?symbol={exchange}%3A{symbol}&fields=market&no_404=false"
        )
        self.ws = None
        self.connect_timeout = 10
        self.connect_retries = 3
        self.connect_backoff = 2
        self.timeout_seconds = 30
        self.debug_mode = debug_mode

        if not debug_mode:
            logging.getLogger("websocket").setLevel(logging.WARNING)
            logger.setLevel(logging.WARNING)

    @classmethod
    def _get_auth_token(cls) -> str:
        """Exchange configured TradingView session cookies for a WebSocket token."""
        if cls._auth_checked:
            return cls._cached_auth_token or "unauthorized_user_token"

        cls._auth_checked = True
        env_path = Path(__file__).resolve().parents[1] / ".env"
        raw_cookie = (dotenv_values(env_path).get("TRADINGVIEW_COOKIE") or "").strip()
        cookie_header = cls._session_cookie_header(raw_cookie)
        if not cookie_header:
            return "unauthorized_user_token"

        try:
            response = requests.get(
                "https://www.tradingview.com/",
                headers={
                    "Cookie": cookie_header,
                    "User-Agent": cls._user_agent(),
                },
                timeout=10,
            )
            response.raise_for_status()
            match = re.search(r'"auth_token":"([^"]+)"', response.text)
            if match:
                cls._cached_auth_token = match.group(1)
        except requests.RequestException as exc:
            logger.warning("Unable to authenticate TradingView session: %s", exc)

        return cls._cached_auth_token or "unauthorized_user_token"

    @staticmethod
    def _session_cookie_header(raw_cookie: str) -> str:
        """Keep only the two cookies required to obtain a chart auth token."""
        cookie_parts: Dict[str, str] = {}
        for part in raw_cookie.split(";"):
            key, separator, value = part.strip().partition("=")
            if separator and key in {"sessionid", "sessionid_sign"}:
                cookie_parts[key] = value
        if "sessionid" not in cookie_parts:
            return ""
        return "; ".join(
            f"{key}={cookie_parts[key]}"
            for key in ("sessionid", "sessionid_sign")
            if key in cookie_parts
        )

    @staticmethod
    def _user_agent() -> str:
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )

    def _initialize_sessions(self, quote_session: str, chart_session: str):
        """Initialize TradingView sessions with configured login when available."""
        self.send_message("set_auth_token", [self._get_auth_token()])
        self.send_message("set_locale", ["en", "US"])
        self.send_message("chart_create_session", [chart_session, ""])
        self.send_message("quote_create_session", [quote_session])
        self.send_message("quote_set_fields", [quote_session, *self._get_quote_fields()])
        self.send_message("quote_hibernate_all", [quote_session])

    def _open_websocket(self) -> Optional[str]:
        last_error: Optional[Exception] = None
        for attempt in range(1, self.connect_retries + 1):
            if self.ws is not None:
                try:
                    self.ws.close()
                except Exception:
                    pass
            try:
                self.ws = create_connection(
                    self.ws_url,
                    headers=self.request_header,
                    timeout=self.connect_timeout,
                )
                return None
            except Exception as exc:
                last_error = exc
                if attempt < self.connect_retries:
                    time.sleep(self.connect_backoff * attempt)
        return f"Error initializing WebSocket: {last_error}"

    def get_ohlcv_data(
        self,
        symbol: str,
        timeframe: str = "1D",
        bars_count: int = 10,
        timeout: int = 30,
        include_open_interest: bool = True,
    ) -> Dict[str, Any]:
        """
        Retrieves OHLCV data for a specific symbol.

        Args:
            symbol: Symbol in 'EXCHANGE:SYMBOL' format (e.g., 'BINANCE:BTCUSDT')
            timeframe: Desired timeframe ('1m', '5m', '15m', '30m', '1h', '1D', '1W', '1M')
            bars_count: Number of historical bars to retrieve
            timeout: Maximum wait time in seconds
            include_open_interest: Fetch and merge the daily TradingView OI service
                symbol. This only applies to the 1D timeframe.
        """
        start_time = time.time()
        result = {
            "success": False,
            "symbol": symbol,
            "timeframe": timeframe,
            "bars_requested": bars_count,
            "bars_received": 0,
            "data": [],
            "metadata": {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "processing_time_seconds": 0,
                "error": None,
            },
        }

        try:
            conn_error = self._open_websocket()
            if conn_error:
                result["metadata"]["error"] = conn_error
                return result

            quote_session = self.generate_session(prefix="qs_")
            chart_session = self.generate_session(prefix="cs_")
            self._initialize_sessions(quote_session, chart_session)
            self._add_symbol_to_sessions_custom(
                quote_session, chart_session, symbol, timeframe, bars_count
            )

            data_generator = self.get_data()
            packet_count = 0
            for packet in data_generator:
                packet_count += 1

                if time.time() - start_time > timeout:
                    result["metadata"]["error"] = f"Timeout after {timeout} seconds"
                    break

                if isinstance(packet, dict) and "m" in packet:
                    if packet["m"] == "timescale_update":
                        ohlc_data = self._extract_ohlc_from_packet(packet)
                        if ohlc_data:
                            result["success"] = True
                            result["data"] = ohlc_data
                            result["bars_received"] = len(ohlc_data)
                            break

                    if packet["m"] in ["protocol_error", "critical_error"]:
                        error_msg = packet.get("p", "Unknown error")
                        result["metadata"]["error"] = f"Server error: {error_msg}"
                        break

                if packet_count >= 50:
                    result["metadata"]["error"] = "No OHLC data found in 50 packets"
                    break

        except Exception as error:
            result["metadata"]["error"] = str(error)

        finally:
            result["metadata"]["processing_time_seconds"] = round(time.time() - start_time, 2)
            if self.ws is not None:
                try:
                    self.ws.close()
                except Exception:
                    pass

        if (
            include_open_interest
            and timeframe == "1D"
            and not symbol.endswith("_OI")
            and result["success"]
        ):
            oi_extractor = OHLCVExtractor(debug_mode=self.debug_mode)
            oi_result = oi_extractor.get_ohlcv_data(
                self._open_interest_symbol(symbol),
                timeframe="1D",
                bars_count=bars_count,
                timeout=timeout,
                include_open_interest=False,
            )
            self._merge_open_interest_result(result, oi_result)
            result["metadata"]["processing_time_seconds"] = round(
                time.time() - start_time, 2
            )

        return result

    def get_ohlcv_history(
        self,
        symbol: str,
        timeframe: str,
        start_ts: int,
        end_ts: Optional[int] = None,
        chunk_size: int = 5000,
        timeout: int = 60,
        max_packets: int = 500,
        idle_timeout: int = 30,
        include_open_interest: bool = True,
    ) -> Dict[str, Any]:
        """
        Retrieves OHLCV history between start_ts and end_ts using pagination.

        Args:
            symbol: Symbol in 'EXCHANGE:SYMBOL' format.
            timeframe: Timeframe string (e.g., '5m', '1h', '1D').
            start_ts: Start timestamp (seconds since epoch, UTC).
            end_ts: End timestamp (seconds since epoch, UTC). Defaults to now.
            chunk_size: Bars per request.
            timeout: Maximum total wait time in seconds.
            max_packets: Safety cap to avoid infinite loops.
            idle_timeout: Max seconds to wait without new data after a request.
            include_open_interest: Fetch and merge the daily TradingView OI service
                symbol. This only applies to the 1D timeframe.
        """
        start_time = time.time()
        end_ts = end_ts or int(time.time())
        result = {
            "success": False,
            "symbol": symbol,
            "timeframe": timeframe,
            "bars_requested": None,
            "bars_received": 0,
            "data": [],
            "metadata": {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "processing_time_seconds": 0,
                "error": None,
            },
        }

        collected: Dict[int, Dict[str, Any]] = {}

        try:
            conn_error = self._open_websocket()
            if conn_error:
                result["metadata"]["error"] = conn_error
                return result
            try:
                self.ws.settimeout(5)
            except Exception:
                pass

            quote_session = self.generate_session(prefix="qs_")
            chart_session = self.generate_session(prefix="cs_")
            self._initialize_sessions(quote_session, chart_session)
            self._add_symbol_to_sessions_custom(
                quote_session, chart_session, symbol, timeframe, chunk_size
            )

            packet_count = 0
            last_count = 0
            pending_request = False
            last_progress_time = time.time()

            while True:
                if packet_count >= max_packets:
                    result["metadata"]["error"] = "Max packet limit reached"
                    break

                if time.time() - start_time > timeout:
                    result["metadata"]["error"] = f"Timeout after {timeout} seconds"
                    break

                if pending_request and (time.time() - last_progress_time) > idle_timeout:
                    result["metadata"]["error"] = "No additional data returned"
                    break

                try:
                    raw = self.ws.recv()
                except WebSocketTimeoutException:
                    continue
                except WebSocketConnectionClosedException:
                    result["metadata"]["error"] = "WebSocket connection closed"
                    break

                if re.match(r"~m~\d+~m~~h~\d+$", raw):
                    try:
                        self.ws.recv()
                    except WebSocketTimeoutException:
                        pass
                    try:
                        self.ws.send(raw)
                    except Exception:
                        pass
                    continue

                packet_count += 1
                split_result = [x for x in re.split(r"~m~\d+~m~", raw) if x]
                for item in split_result:
                    try:
                        packet = json.loads(item)
                    except Exception:
                        continue

                    if isinstance(packet, dict) and packet.get("m") == "timescale_update":
                        ohlc_data = self._extract_ohlc_from_packet(packet)
                        if not ohlc_data:
                            continue

                        for bar in ohlc_data:
                            timestamp = bar.get("timestamp")
                            if timestamp is None:
                                continue
                            collected[int(timestamp)] = bar

                        if len(collected) > last_count:
                            last_count = len(collected)
                            last_progress_time = time.time()
                            pending_request = False

                        earliest_ts = min(collected.keys())
                        if earliest_ts <= start_ts:
                            result["success"] = True
                            raise StopIteration

                        if not pending_request:
                            self.send_message(
                                "request_more_data",
                                [chart_session, "sds_1", int(chunk_size)],
                            )
                            pending_request = True

                    if isinstance(packet, dict) and packet.get("m") in [
                        "protocol_error",
                        "critical_error",
                    ]:
                        error_msg = packet.get("p", "Unknown error")
                        result["metadata"]["error"] = f"Server error: {error_msg}"
                        raise StopIteration

            if collected and result["metadata"]["error"] is None:
                result["success"] = True

        except StopIteration:
            if result["metadata"]["error"] is None:
                result["success"] = True

        except Exception as error:
            result["metadata"]["error"] = str(error)

        finally:
            result["metadata"]["processing_time_seconds"] = round(time.time() - start_time, 2)
            if self.ws is not None:
                try:
                    self.ws.close()
                except Exception:
                    pass

        replay_windows = 0
        if (
            collected
            and min(collected) > start_ts
            and timeframe not in {"1D", "1W", "1M"}
            and self._get_auth_token() != "unauthorized_user_token"
        ):
            reference_ts = min(collected) - 1
            replay_chunk_size = min(max(1, int(chunk_size)), 5000)
            while min(collected) > start_ts:
                replay_result = self.get_ohlcv_replay_window(
                    symbol=symbol,
                    timeframe=timeframe,
                    reference_ts=reference_ts,
                    bars_count=replay_chunk_size,
                    timeout=min(timeout, 60),
                )
                if not replay_result.get("success"):
                    replay_error = (replay_result.get("metadata") or {}).get("error")
                    result["metadata"]["error"] = (
                        f"Replay backfill failed: {replay_error or 'No data returned'}"
                    )
                    break

                previous_earliest = min(collected)
                for bar in replay_result.get("data") or []:
                    timestamp = bar.get("timestamp")
                    if timestamp is not None:
                        collected[int(timestamp)] = bar
                current_earliest = min(collected)
                if current_earliest >= previous_earliest:
                    result["metadata"]["error"] = "Replay backfill made no progress"
                    break

                replay_windows += 1
                reference_ts = current_earliest - 1

            if min(collected) <= start_ts:
                result["success"] = True
                result["metadata"]["error"] = None

        result["metadata"]["replay_windows"] = replay_windows

        if collected:
            filtered = [
                bar
                for ts, bar in sorted(collected.items())
                if start_ts <= ts <= end_ts
            ]
            result["data"] = filtered
            result["bars_received"] = len(filtered)

        if not result["success"] and result["metadata"]["error"] is None:
            result["metadata"]["error"] = "No data returned"

        if (
            include_open_interest
            and timeframe == "1D"
            and not symbol.endswith("_OI")
            and result["success"]
        ):
            oi_extractor = OHLCVExtractor(debug_mode=self.debug_mode)
            oi_result = oi_extractor.get_ohlcv_history(
                symbol=self._open_interest_symbol(symbol),
                timeframe="1D",
                start_ts=start_ts,
                end_ts=end_ts,
                chunk_size=chunk_size,
                timeout=timeout,
                max_packets=max_packets,
                idle_timeout=idle_timeout,
                include_open_interest=False,
            )
            self._merge_open_interest_result(result, oi_result)
            result["metadata"]["processing_time_seconds"] = round(
                time.time() - start_time, 2
            )

        return result

    def get_ohlcv_replay_window(
        self,
        symbol: str,
        timeframe: str,
        reference_ts: int,
        bars_count: int = 5000,
        timeout: int = 60,
    ) -> Dict[str, Any]:
        """Fetch bars ending at a historical replay point using an authenticated session."""
        started_at = time.time()
        result: Dict[str, Any] = {
            "success": False,
            "symbol": symbol,
            "timeframe": timeframe,
            "bars_requested": bars_count,
            "bars_received": 0,
            "data": [],
            "metadata": {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "processing_time_seconds": 0,
                "error": None,
            },
        }
        if self._get_auth_token() == "unauthorized_user_token":
            result["metadata"]["error"] = "Authenticated TradingView session required"
            return result

        collected: Dict[int, Dict[str, Any]] = {}
        try:
            conn_error = self._open_websocket()
            if conn_error:
                result["metadata"]["error"] = conn_error
                return result
            try:
                self.ws.settimeout(5)
            except Exception:
                pass

            quote_session = self.generate_session(prefix="qs_")
            chart_session = self.generate_session(prefix="cs_")
            replay_session = self.generate_session(prefix="rs_")
            self._initialize_sessions(quote_session, chart_session)

            adjustment = "none" if symbol.endswith("_OI") else "splits"
            symbol_init = {"symbol": symbol, "adjustment": adjustment}
            self.send_message("replay_create_session", [replay_session])
            self.send_message(
                "replay_add_series",
                [
                    replay_session,
                    "req_replay_addseries",
                    f"={json.dumps(symbol_init)}",
                    self._convert_timeframe(timeframe),
                ],
            )
            self.send_message(
                "replay_reset",
                [replay_session, "req_replay_reset", int(reference_ts)],
            )
            chart_init = {"replay": replay_session, "symbol": symbol_init}
            self.send_message(
                "resolve_symbol",
                [chart_session, "sds_sym_1", f"={json.dumps(chart_init)}"],
            )
            self.send_message(
                "create_series",
                [
                    chart_session,
                    "sds_1",
                    "s1",
                    "sds_sym_1",
                    self._convert_timeframe(timeframe),
                    min(max(1, int(bars_count)), 5000),
                    "",
                ],
            )

            while time.time() - started_at <= timeout:
                try:
                    raw = self.ws.recv()
                except WebSocketTimeoutException:
                    continue
                except WebSocketConnectionClosedException:
                    result["metadata"]["error"] = "WebSocket connection closed"
                    break

                if re.match(r"~m~\d+~m~~h~\d+$", raw):
                    try:
                        self.ws.send(raw)
                    except Exception:
                        pass
                    continue

                for item in [x for x in re.split(r"~m~\d+~m~", raw) if x]:
                    try:
                        packet = json.loads(item)
                    except Exception:
                        continue
                    if packet.get("m") == "timescale_update":
                        for bar in self._extract_ohlc_from_packet(packet):
                            timestamp = bar.get("timestamp")
                            if timestamp is not None:
                                collected[int(timestamp)] = bar
                        if collected:
                            result["success"] = True
                            raise StopIteration
                    if packet.get("m") in {
                        "series_error",
                        "symbol_error",
                        "protocol_error",
                        "critical_error",
                    }:
                        result["metadata"]["error"] = str(packet.get("p"))
                        raise StopIteration

        except StopIteration:
            pass
        except Exception as error:
            result["metadata"]["error"] = str(error)
        finally:
            result["metadata"]["processing_time_seconds"] = round(
                time.time() - started_at, 2
            )
            if self.ws is not None:
                try:
                    self.ws.close()
                except Exception:
                    pass

        if collected:
            result["data"] = [bar for _, bar in sorted(collected.items())]
            result["bars_received"] = len(result["data"])
        if not result["success"] and result["metadata"]["error"] is None:
            result["metadata"]["error"] = f"Timeout after {timeout} seconds"
        return result

    @staticmethod
    def _open_interest_symbol(symbol: str) -> str:
        """Return TradingView's daily open-interest service symbol."""
        if symbol.endswith("_OI"):
            return symbol
        return f"{symbol}_OI"

    @staticmethod
    def _merge_open_interest_result(
        price_result: Dict[str, Any], oi_result: Dict[str, Any]
    ) -> None:
        """Merge OI close values into price bars by UTC calendar date."""
        oi_by_date: Dict[str, Any] = {}
        if oi_result.get("success"):
            for oi_bar in oi_result.get("data") or []:
                timestamp = oi_bar.get("timestamp")
                if timestamp is None:
                    continue
                date_value = datetime.fromtimestamp(
                    timestamp, tz=timezone.utc
                ).strftime("%Y-%m-%d")
                oi_value = oi_bar.get("close")
                # TradingView can emit 0 as an unavailable value on a contract's
                # final trading day. Do not overwrite a previously valid OI with it.
                if oi_value in (None, 0, 0.0, "0", "0.0"):
                    continue
                oi_by_date[date_value] = oi_value

        matched = 0
        for price_bar in price_result.get("data") or []:
            timestamp = price_bar.get("timestamp")
            if timestamp is None:
                price_bar["oi"] = None
                continue
            date_value = datetime.fromtimestamp(
                timestamp, tz=timezone.utc
            ).strftime("%Y-%m-%d")
            price_bar["oi"] = oi_by_date.get(date_value)
            if price_bar["oi"] is not None:
                matched += 1

        price_result["metadata"]["open_interest"] = {
            "symbol": oi_result.get("symbol"),
            "bars_received": oi_result.get("bars_received", 0),
            "bars_matched": matched,
            "error": (oi_result.get("metadata") or {}).get("error"),
        }

    def _convert_timeframe(self, timeframe: str) -> str:
        """
        Converts timeframe string to TradingView WebSocket format.
        """
        tf_map = {
            "1m": "1",
            "5m": "5",
            "15m": "15",
            "30m": "30",
            "1h": "60",
            "2h": "120",
            "4h": "240",
            "1D": "1D",
            "1W": "1W",
            "1M": "1M",
        }
        return tf_map.get(timeframe, timeframe)

    def _add_symbol_to_sessions_custom(
        self,
        quote_session: str,
        chart_session: str,
        exchange_symbol: str,
        timeframe: str,
        bars_count: int,
    ):
        """
        Adds the symbol to sessions with custom timeframe and bar count.
        """
        adjustment = "none" if exchange_symbol.endswith("_OI") else "splits"
        resolve_symbol = json.dumps(
            {"adjustment": adjustment, "symbol": exchange_symbol}
        )
        ws_timeframe = self._convert_timeframe(timeframe)

        self.send_message("quote_add_symbols", [quote_session, f"={resolve_symbol}"])
        self.send_message("resolve_symbol", [chart_session, "sds_sym_1", f"={resolve_symbol}"])
        self.send_message(
            "create_series",
            [chart_session, "sds_1", "s1", "sds_sym_1", ws_timeframe, bars_count, ""],
        )
        self.send_message("quote_fast_symbols", [quote_session, exchange_symbol])
        self.send_message(
            "create_study",
            [
                chart_session,
                "st1",
                "st1",
                "sds_1",
                "Volume@tv-basicstudies-246",
                {"length": 20, "col_prev_close": "false"},
            ],
        )
        self.send_message("quote_hibernate_all", [quote_session])

    def _extract_ohlc_from_packet(self, packet: Dict) -> List[Dict[str, Any]]:
        """
        Extracts OHLC data from a response packet.
        """
        ohlc_bars: List[Dict[str, Any]] = []
        ohlc_series = []

        try:
            if "p" in packet and len(packet["p"]) > 1:
                p_data = packet["p"]

                if isinstance(p_data, list):
                    for item in p_data:
                        if isinstance(item, dict) and "sds_1" in item:
                            sds_data = item["sds_1"]

                            if isinstance(sds_data, dict) and "s" in sds_data:
                                ohlc_series = sds_data["s"]

                                for bar in ohlc_series:
                                    if isinstance(bar, dict) and "v" in bar and len(bar["v"]) >= 6:
                                        timestamp = bar["v"][0]
                                        open_price = bar["v"][1]
                                        high_price = bar["v"][2]
                                        low_price = bar["v"][3]
                                        close_price = bar["v"][4]
                                        volume = bar["v"][5]

                                        change_percent = 0
                                        if open_price > 0:
                                            change_percent = (
                                                (close_price - open_price) / open_price
                                            ) * 100

                                        ohlc_bars.append(
                                            {
                                                "timestamp": timestamp,
                                                "datetime": datetime.fromtimestamp(
                                                    timestamp, tz=timezone.utc
                                                ).isoformat(),
                                                "date": datetime.fromtimestamp(
                                                    timestamp, tz=timezone.utc
                                                ).strftime("%Y-%m-%d"),
                                                "time": datetime.fromtimestamp(
                                                    timestamp, tz=timezone.utc
                                                ).strftime("%H:%M:%S"),
                                                "open": open_price,
                                                "high": high_price,
                                                "low": low_price,
                                                "close": close_price,
                                                "volume": volume,
                                                "change_percent": round(change_percent, 4),
                                            }
                                        )

                                break
        except Exception as error:
            logger.debug("Error extracting OHLC data: %s", error)

        return ohlc_bars

    def get_multiple_symbols_ohlcv(
        self,
        symbols: List[str],
        timeframe: str = "1D",
        bars_count: int = 10,
        timeout: int = 30,
    ) -> Dict[str, Any]:
        """
        Retrieves OHLCV data for multiple symbols.
        """
        results = {
            "success": True,
            "total_symbols": len(symbols),
            "successful_symbols": 0,
            "failed_symbols": 0,
            "timeframe": timeframe,
            "bars_requested": bars_count,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": {},
            "errors": {},
        }

        for symbol in symbols:
            if self.debug_mode:
                logger.debug("Processing %s", symbol)

            try:
                extractor = OHLCVExtractor(debug_mode=self.debug_mode)
                symbol_data = extractor.get_ohlcv_data(symbol, timeframe, bars_count, timeout)

                if symbol_data["success"]:
                    results["data"][symbol] = symbol_data
                    results["successful_symbols"] += 1
                else:
                    results["errors"][symbol] = symbol_data["metadata"]["error"]
                    results["failed_symbols"] += 1

            except Exception as error:
                results["errors"][symbol] = str(error)
                results["failed_symbols"] += 1

            time.sleep(1)

        if results["failed_symbols"] > 0:
            results["success"] = False

        return results


def get_ohlcv_json(
    symbol: str,
    timeframe: str = "1D",
    bars_count: int = 10,
    save_to_file: bool = False,
    filename: Optional[str] = None,
    debug: bool = False,
) -> Dict[str, Any]:
    """
    Convenience function to retrieve OHLCV data for a symbol.
    """
    extractor = OHLCVExtractor(debug_mode=debug)
    result = extractor.get_ohlcv_data(symbol, timeframe, bars_count)

    if save_to_file:
        if not filename:
            safe_symbol = symbol.replace(":", "_")
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            filename = f"ohlcv_{safe_symbol}_{timeframe}_{timestamp}.json"

        with open(filename, "w", encoding="utf-8") as file_handle:
            json.dump(result, file_handle, indent=2)

        if debug:
            logger.debug("Data saved to: %s", filename)

    return result


def get_multiple_ohlcv_json(
    symbols: List[str],
    timeframe: str = "1D",
    bars_count: int = 10,
    save_to_file: bool = False,
    filename: Optional[str] = None,
    debug: bool = False,
) -> Dict[str, Any]:
    """
    Convenience function to retrieve OHLCV data for multiple symbols.
    """
    extractor = OHLCVExtractor(debug_mode=debug)
    result = extractor.get_multiple_symbols_ohlcv(symbols, timeframe, bars_count)

    if save_to_file:
        if not filename:
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            filename = f"ohlcv_multiple_{timeframe}_{timestamp}.json"

        with open(filename, "w", encoding="utf-8") as file_handle:
            json.dump(result, file_handle, indent=2)

        if debug:
            logger.debug("Data saved to: %s", filename)

    return result
