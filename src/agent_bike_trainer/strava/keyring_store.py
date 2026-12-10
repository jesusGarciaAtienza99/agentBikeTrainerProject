"""OS-backed storage for Strava OAuth tokens."""

import json
from typing import Optional

import keyring

from agent_bike_trainer.strava.auth import OAuthTokens, StravaAuthError


class KeyringTokenStore:
    """Stores a user's token bundle in the operating system credential store."""

    def __init__(
        self,
        athlete_key: str = "default",
        service_name: str = "agent-bike-trainer.strava",
    ) -> None:
        if not athlete_key:
            raise ValueError("athlete_key is required")
        self._athlete_key = athlete_key
        self._service_name = service_name

    def load(self) -> Optional[OAuthTokens]:
        serialized = keyring.get_password(self._service_name, self._athlete_key)
        if serialized is None:
            return None
        try:
            payload = json.loads(serialized)
            return OAuthTokens(
                access_token=payload["access_token"],
                refresh_token=payload["refresh_token"],
                expires_at=int(payload["expires_at"]),
                scopes=tuple(payload["scopes"]),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise StravaAuthError("Stored Strava credentials are invalid") from exc

    def save(self, tokens: OAuthTokens) -> None:
        serialized = json.dumps(
            {
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "expires_at": tokens.expires_at,
                "scopes": list(tokens.scopes),
            }
        )
        keyring.set_password(self._service_name, self._athlete_key, serialized)

    def clear(self) -> None:
        if keyring.get_password(self._service_name, self._athlete_key) is not None:
            keyring.delete_password(self._service_name, self._athlete_key)
