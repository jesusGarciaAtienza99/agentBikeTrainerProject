import time
import threading
import unittest
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx

from agent_bike_trainer.cli import OAuthCallbackServer, _parse_redirect_uri
from agent_bike_trainer.strava import (
    ActivityDetails,
    ActivitySummary,
    AuthorizationRequired,
    OAuthTokens,
    StravaClient,
    StravaOAuth,
)


class InMemoryTokenStore:
    def __init__(self, tokens=None):
        self.tokens = tokens

    def load(self):
        return self.tokens

    def save(self, tokens):
        self.tokens = tokens

    def clear(self):
        self.tokens = None


class StravaConnectivityTests(unittest.TestCase):
    def test_oauth_callback_accepts_matching_state_and_code(self):
        server = OAuthCallbackServer(("127.0.0.1", 0), "expected-state")
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        try:
            response = httpx.get(
                "http://127.0.0.1:{}/callback".format(server.server_address[1]),
                params={"state": "expected-state", "code": "one-time-code"},
            )
            thread.join(timeout=3)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(server.authorization_code, "one-time-code")
        finally:
            server.server_close()

    def test_oauth_callback_rejects_mismatched_state(self):
        server = OAuthCallbackServer(("127.0.0.1", 0), "expected-state")
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        try:
            response = httpx.get(
                "http://127.0.0.1:{}/callback".format(server.server_address[1]),
                params={"state": "wrong-state", "code": "one-time-code"},
            )
            thread.join(timeout=3)
            self.assertEqual(response.status_code, 400)
            self.assertIsNone(server.authorization_code)
        finally:
            server.server_close()

    def test_redirect_uri_must_be_local_callback(self):
        self.assertEqual(
            _parse_redirect_uri("http://localhost:8765/callback"),
            ("127.0.0.1", 8765),
        )
        with self.assertRaises(ValueError):
            _parse_redirect_uri("https://example.com/callback")

    def test_authorization_url_contains_state_and_minimal_scope(self):
        oauth = StravaOAuth(
            "client-id",
            "client-secret",
            "http://localhost/callback",
            InMemoryTokenStore(),
            http_client=httpx.Client(transport=httpx.MockTransport(lambda request: None)),
        )

        query = parse_qs(urlparse(oauth.authorization_url("csrf-state")).query)

        self.assertEqual(query["state"], ["csrf-state"])
        self.assertEqual(query["scope"], ["activity:read"])
        oauth.close()

    def test_missing_authorization_is_explicit(self):
        oauth = StravaOAuth(
            "client-id",
            "client-secret",
            "http://localhost/callback",
            InMemoryTokenStore(),
        )

        with self.assertRaises(AuthorizationRequired):
            oauth.access_token()
        oauth.close()

    def test_exchange_code_persists_tokens_without_returning_them(self):
        store = InMemoryTokenStore()

        def respond(request):
            self.assertEqual(request.url.path, "/oauth/token")
            return httpx.Response(
                200,
                json={
                    "access_token": "access-secret",
                    "refresh_token": "refresh-secret",
                    "expires_at": int(time.time()) + 3600,
                    "scope": "activity:read",
                },
            )

        oauth = StravaOAuth(
            "client-id",
            "client-secret",
            "http://localhost/callback",
            store,
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )

        result = oauth.exchange_code("authorization-code")

        self.assertIsNone(result)
        self.assertEqual(store.tokens.access_token, "access-secret")
        oauth.close()

    def test_expired_access_token_refreshes_and_persists_rotated_refresh_token(self):
        store = InMemoryTokenStore(
            OAuthTokens("expired", "old-refresh", int(time.time()) - 1, ("activity:read",))
        )

        def respond(request):
            self.assertEqual(request.url.path, "/oauth/token")
            return httpx.Response(
                200,
                json={
                    "access_token": "new-access",
                    "refresh_token": "new-refresh",
                    "expires_at": int(time.time()) + 3600,
                    "scope": "activity:read",
                },
            )

        oauth = StravaOAuth(
            "client-id",
            "client-secret",
            "http://localhost/callback",
            store,
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )

        self.assertEqual(oauth.access_token(), "new-access")
        self.assertEqual(store.tokens.refresh_token, "new-refresh")
        oauth.close()

    def test_activity_listing_uses_token_and_returns_typed_summaries(self):
        def respond(request):
            self.assertEqual(
                request.headers["Authorization"], "Bearer access-token"
            )
            self.assertEqual(request.url.params["per_page"], "5")
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 42,
                        "name": "Morning ride",
                        "sport_type": "Ride",
                        "distance": 1234.5,
                        "moving_time": 300,
                        "elapsed_time": 360,
                        "start_date_local": "2026-12-10T07:00:00Z",
                    }
                ],
            )

        client = StravaClient(
            authenticator=StaticAuthenticator("access-token"),
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )

        activities = client.list_activities(
            after=datetime(2026, 12, 1, tzinfo=timezone.utc), per_page=5
        )

        self.assertEqual(activities, [
            ActivitySummary(
                id=42,
                name="Morning ride",
                sport_type="Ride",
                distance_meters=1234.5,
                moving_time_seconds=300,
                elapsed_time_seconds=360,
                start_date_local="2026-12-10T07:00:00Z",
            )
        ])
        client.close()

    def test_activity_page_size_is_bounded(self):
        client = StravaClient(authenticator=StaticAuthenticator("access-token"))

        with self.assertRaises(ValueError):
            client.list_activities(per_page=201)
        client.close()

    def test_activity_details_include_training_metrics_and_full_payload(self):
        def respond(request):
            self.assertEqual(request.url.path, "/api/v3/activities/42")
            self.assertEqual(request.url.params["include_all_efforts"], "true")
            return httpx.Response(
                200,
                json={
                    "id": 42,
                    "name": "Tempo ride",
                    "sport_type": "Ride",
                    "distance": 40000,
                    "moving_time": 3600,
                    "elapsed_time": 3700,
                    "start_date_local": "2026-12-10T07:00:00Z",
                    "total_elevation_gain": 500,
                    "average_watts": 180.5,
                    "weighted_average_watts": 205,
                    "average_heartrate": 148,
                    "average_cadence": 88,
                    "suffer_score": 72,
                    "segment_efforts": [{"name": "Climb"}],
                    "future_metric": 123,
                },
            )

        client = StravaClient(
            authenticator=StaticAuthenticator("access-token"),
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )
        try:
            activity = client.get_activity(42)
            self.assertIsInstance(activity, ActivityDetails)
            self.assertEqual(activity.average_watts, 180.5)
            self.assertEqual(activity.weighted_average_watts, 205)
            self.assertEqual(activity.average_heartrate_bpm, 148)
            self.assertEqual(activity.average_cadence_rpm, 88)
            self.assertEqual(activity.raw_data["segment_efforts"], [{"name": "Climb"}])
            self.assertEqual(activity.raw_data["future_metric"], 123)
        finally:
            client.close()

    def test_activity_streams_return_per_point_training_data(self):
        def respond(request):
            self.assertEqual(request.url.path, "/api/v3/activities/42/streams")
            self.assertIn("heartrate", request.url.params["keys"])
            self.assertEqual(request.url.params["key_by_type"], "true")
            return httpx.Response(
                200,
                json={
                    "time": {"data": [0, 1, 2]},
                    "watts": {"data": [120, 180, 220]},
                    "heartrate": {"data": [110, 125, 140]},
                },
            )

        client = StravaClient(
            authenticator=StaticAuthenticator("access-token"),
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )
        try:
            streams = client.get_activity_streams(42)
            self.assertEqual(streams["watts"]["data"], [120, 180, 220])
            self.assertEqual(streams["heartrate"]["data"], [110, 125, 140])
        finally:
            client.close()


class StaticAuthenticator:
    def __init__(self, token):
        self._token = token

    def auth_headers(self):
        return {"Authorization": "Bearer {}".format(self._token)}


if __name__ == "__main__":
    unittest.main()
