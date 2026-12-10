"""OAuth handling, separated from token storage and API requests."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Mapping, Optional, Protocol, Tuple
from urllib.parse import urlencode

import httpx


class StravaAuthError(RuntimeError):
    """Raised when Strava authentication cannot be completed."""


class AuthorizationRequired(StravaAuthError):
    """Raised when the athlete has not authorized this application."""


@dataclass(frozen=True)
class OAuthTokens:
    access_token: str
    refresh_token: str
    expires_at: int
    scopes: Tuple[str, ...]


class TokenStore(Protocol):
    def load(self) -> Optional[OAuthTokens]:
        ...

    def save(self, tokens: OAuthTokens) -> None:
        ...

    def clear(self) -> None:
        ...


class RequestAuthenticator(Protocol):
    def auth_headers(self) -> Mapping[str, str]:
        ...


class StravaOAuth:
    """Implements Strava OAuth while delegating persistence to a TokenStore."""

    authorization_endpoint = "https://www.strava.com/oauth/authorize"
    token_endpoint = "https://www.strava.com/oauth/token"

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        token_store: TokenStore,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        if not client_id or not client_secret or not redirect_uri:
            raise ValueError("client_id, client_secret, and redirect_uri are required")
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._token_store = token_store
        self._http = http_client if http_client is not None else httpx.Client(timeout=20.0)
        self._owns_http = http_client is None

    def authorization_url(
        self,
        state: str,
        scopes: Tuple[str, ...] = ("activity:read",),
    ) -> str:
        if not state:
            raise ValueError("state is required for OAuth CSRF protection")
        if not scopes:
            raise ValueError("at least one OAuth scope is required")
        query = urlencode(
            {
                "client_id": self._client_id,
                "redirect_uri": self._redirect_uri,
                "response_type": "code",
                "approval_prompt": "auto",
                "scope": ",".join(scopes),
                "state": state,
            }
        )
        return "{}?{}".format(self.authorization_endpoint, query)

    def exchange_code(self, code: str) -> None:
        if not code:
            raise ValueError("authorization code is required")
        self._request_tokens(
            {
                "grant_type": "authorization_code",
                "code": code,
            }
        )

    def access_token(self) -> str:
        tokens = self._token_store.load()
        if tokens is None:
            raise AuthorizationRequired(
                "Strava authorization is required; create an authorization URL first"
            )
        if tokens.expires_at <= int(time.time()) + 60:
            tokens = self._request_tokens(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": tokens.refresh_token,
                }
            )
        return tokens.access_token

    def auth_headers(self) -> Mapping[str, str]:
        return {"Authorization": "Bearer {}".format(self.access_token())}

    def revoke_local_authorization(self) -> None:
        """Remove locally stored tokens; this does not revoke access at Strava."""
        self._token_store.clear()

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "StravaOAuth":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _request_tokens(self, data: dict) -> OAuthTokens:
        form_data = {
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }
        form_data.update(data)
        try:
            response = self._http.post(self.token_endpoint, data=form_data)
        except httpx.RequestError as exc:
            raise StravaAuthError("Could not reach Strava's OAuth endpoint") from exc
        if response.is_error:
            raise StravaAuthError(
                "Strava's OAuth endpoint returned HTTP {}".format(response.status_code)
            )
        try:
            payload = response.json()
            tokens = OAuthTokens(
                access_token=payload["access_token"],
                refresh_token=payload["refresh_token"],
                expires_at=int(payload["expires_at"]),
                scopes=tuple(payload.get("scope", "").split()),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise StravaAuthError("Strava returned an invalid token response") from exc
        if not tokens.access_token or not tokens.refresh_token:
            raise StravaAuthError("Strava returned empty OAuth tokens")
        self._token_store.save(tokens)
        return tokens
