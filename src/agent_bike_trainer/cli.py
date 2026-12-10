"""Local command-line flow for authorizing Strava and listing activities."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from agent_bike_trainer.strava import (
    KeyringTokenStore,
    ActivitySummary,
    OAuthTokens,
    StravaAPIError,
    StravaAuthError,
    StravaClient,
    StravaOAuth,
)

DEFAULT_REDIRECT_URI = "http://localhost:8765/callback"
CALLBACK_TIMEOUT_SECONDS = 180


class OAuthCallbackError(RuntimeError):
    """Raised when the local OAuth callback is invalid or does not arrive."""


class OAuthCallbackServer(HTTPServer):
    """Receives one Strava redirect on loopback and validates its OAuth state."""

    def __init__(self, server_address: Tuple[str, int], expected_state: str) -> None:
        self.expected_state = expected_state
        self.authorization_code: Optional[str] = None
        self.authorization_error: Optional[str] = None
        super().__init__(server_address, _OAuthCallbackHandler)
        self.timeout = 1

    def process_callback(self, request_path: str) -> Tuple[int, str]:
        parsed = urlsplit(request_path)
        if parsed.path != "/callback":
            return 404, "Not found."

        query = parse_qs(parsed.query)
        states = query.get("state", [])
        if len(states) != 1 or not hmac.compare_digest(
            states[0], self.expected_state
        ):
            self.authorization_error = "OAuth state validation failed."
            return 400, self.authorization_error

        errors = query.get("error", [])
        if errors:
            self.authorization_error = "Strava authorization was denied."
            return 400, self.authorization_error

        codes = query.get("code", [])
        if len(codes) != 1 or not codes[0]:
            self.authorization_error = "The callback did not contain an authorization code."
            return 400, self.authorization_error

        self.authorization_code = codes[0]
        return 200, "Strava connected. You can close this tab and return to the terminal."


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        status, message = self.server.process_callback(self.path)
        body = message.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        # OAuth callback URLs contain one-time authorization codes.
        return


def _parse_redirect_uri(redirect_uri: str) -> Tuple[str, int]:
    try:
        parsed = urlsplit(redirect_uri)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("STRAVA_REDIRECT_URI is invalid") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname not in ("localhost", "127.0.0.1")
        or parsed.path != "/callback"
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise ValueError(
            "STRAVA_REDIRECT_URI must be a local HTTP URL ending in /callback "
            "(for example http://localhost:8765/callback)"
        )
    port = port or 80
    if not 1 <= port <= 65535:
        raise ValueError("STRAVA_REDIRECT_URI contains an invalid port")
    return "127.0.0.1", port


def _authorize(oauth: StravaOAuth, store: KeyringTokenStore, redirect_uri: str) -> None:
    host, port = _parse_redirect_uri(redirect_uri)
    state = secrets.token_urlsafe(32)
    authorization_url = oauth.authorization_url(state)

    try:
        server = OAuthCallbackServer((host, port), state)
    except OSError as exc:
        raise OAuthCallbackError(
            "Could not start the local callback server at {}.".format(redirect_uri)
        ) from exc

    with server:
        print("Opening Strava authorization in your browser...")
        if not webbrowser.open(authorization_url):
            print("Open this URL in your browser:\n{}".format(authorization_url))

        deadline = time.monotonic() + CALLBACK_TIMEOUT_SECONDS
        while (
            server.authorization_code is None
            and server.authorization_error is None
            and time.monotonic() < deadline
        ):
            server.handle_request()

        if server.authorization_error is not None:
            raise OAuthCallbackError(server.authorization_error)
        if server.authorization_code is None:
            raise OAuthCallbackError(
                "Timed out waiting for Strava. Run the command again to retry."
            )
        oauth.exchange_code(server.authorization_code)

    tokens = store.load()
    if tokens is None:
        raise StravaAuthError("Strava authorization completed but no tokens were saved.")
    _require_activity_read_scope(tokens)


def _require_activity_read_scope(tokens: OAuthTokens) -> None:
    if "activity:read" not in tokens.scopes:
        raise StravaAuthError(
            "The authorization did not grant activity:read. "
            "Run again with --reauthorize and approve that permission."
        )


def _format_duration(seconds: Optional[int]) -> str:
    if seconds is None:
        return "-"
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return "{:02d}:{:02d}:{:02d}".format(hours, minutes, seconds)


def _print_activities(activities: List[ActivitySummary]) -> None:
    if not activities:
        print("No activities found.")
        return
    print("{:>12}  {:<12} {:<22} {:>10} {:>12}  {}".format(
        "ID", "Date", "Sport", "Distance", "Moving time", "Activity"
    ))
    print("-" * 91)
    for activity in activities:
        date = (activity.start_date_local or "-")[:10]
        sport = activity.sport_type or "-"
        distance = (
            "{:.2f} km".format(activity.distance_meters / 1000)
            if activity.distance_meters is not None
            else "-"
        )
        print("{:>12}  {:<12} {:<22} {:>10} {:>12}  {}".format(
            activity.id,
            date,
            sport[:22],
            distance,
            _format_duration(activity.moving_time_seconds),
            activity.name,
        ))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Authorize with Strava and show your recent activities."
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="number of recent activities to show (1-200; default: 10)",
    )
    parser.add_argument(
        "--reauthorize",
        action="store_true",
        help="remove locally stored tokens and authorize Strava again",
    )
    parser.add_argument(
        "--activity-id",
        type=int,
        help="show the detailed Strava API response for one activity",
    )
    parser.add_argument(
        "--streams",
        action="store_true",
        help="also download per-point streams; requires --activity-id",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 200:
        print("--limit must be between 1 and 200.", file=sys.stderr)
        return 2
    if args.streams and args.activity_id is None:
        parser.error("--streams requires --activity-id")

    client_id = os.environ.get("STRAVA_CLIENT_ID")
    client_secret = os.environ.get("STRAVA_CLIENT_SECRET")
    redirect_uri = os.environ.get("STRAVA_REDIRECT_URI", DEFAULT_REDIRECT_URI)
    if not client_id or not client_secret:
        print(
            "Set STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET in your environment.",
            file=sys.stderr,
        )
        return 2

    store = KeyringTokenStore()
    try:
        with StravaOAuth(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=redirect_uri,
            token_store=store,
        ) as oauth:
            if args.reauthorize:
                oauth.revoke_local_authorization()

            tokens = store.load()
            if tokens is None:
                _authorize(oauth, store, redirect_uri)
            else:
                _require_activity_read_scope(tokens)

            with StravaClient(oauth) as strava:
                if args.activity_id is not None:
                    activity = strava.get_activity(args.activity_id)
                    print(json.dumps(activity.raw_data, indent=2, ensure_ascii=False))
                    if args.streams:
                        streams = strava.get_activity_streams(args.activity_id)
                        print("\nActivity streams:")
                        print(json.dumps(streams, indent=2, ensure_ascii=False))
                else:
                    activities = strava.list_activities(per_page=args.limit)
                    _print_activities(activities)
        return 0
    except (StravaAuthError, StravaAPIError, OAuthCallbackError, ValueError, OSError) as exc:
        print("Error: {}".format(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
