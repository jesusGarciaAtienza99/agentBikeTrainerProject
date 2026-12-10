"""Small, read-only Strava API client suitable for wrapping as LLM tools."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, List, Mapping, Optional, Sequence

import httpx

from agent_bike_trainer.strava.auth import RequestAuthenticator


class StravaAPIError(RuntimeError):
    """Raised when a Strava API request fails or returns an invalid response."""


DEFAULT_ACTIVITY_STREAM_KEYS = (
    "time",
    "distance",
    "latlng",
    "altitude",
    "velocity_smooth",
    "heartrate",
    "cadence",
    "watts",
    "temp",
    "moving",
    "grade_smooth",
)


@dataclass(frozen=True)
class ActivitySummary:
    id: int
    name: str
    sport_type: Optional[str]
    distance_meters: Optional[float]
    moving_time_seconds: Optional[int]
    elapsed_time_seconds: Optional[int]
    start_date_local: Optional[str]

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "ActivitySummary":
        try:
            return cls(
                id=int(payload["id"]),
                name=str(payload["name"]),
                sport_type=payload.get("sport_type") or payload.get("type"),
                distance_meters=_optional_float(payload.get("distance")),
                moving_time_seconds=_optional_int(payload.get("moving_time")),
                elapsed_time_seconds=_optional_int(payload.get("elapsed_time")),
                start_date_local=payload.get("start_date_local"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise StravaAPIError("Strava returned an invalid activity") from exc


@dataclass(frozen=True)
class ActivityDetails(ActivitySummary):
    """Detailed Strava activity plus its complete API payload."""

    description: Optional[str]
    total_elevation_gain_meters: Optional[float]
    elev_high_meters: Optional[float]
    elev_low_meters: Optional[float]
    average_speed_mps: Optional[float]
    max_speed_mps: Optional[float]
    average_watts: Optional[float]
    weighted_average_watts: Optional[float]
    max_watts: Optional[int]
    average_heartrate_bpm: Optional[float]
    max_heartrate_bpm: Optional[float]
    average_cadence_rpm: Optional[float]
    average_temp_celsius: Optional[float]
    calories: Optional[float]
    kilojoules: Optional[float]
    suffer_score: Optional[int]
    workout_type: Optional[int]
    gear_id: Optional[str]
    timezone: Optional[str]
    device_watts: Optional[bool]
    has_heartrate: Optional[bool]
    raw_data: Mapping[str, Any]

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "ActivityDetails":
        try:
            summary = ActivitySummary.from_payload(payload)
            return cls(
                **summary.__dict__,
                description=_optional_string(payload.get("description")),
                total_elevation_gain_meters=_optional_float(
                    payload.get("total_elevation_gain")
                ),
                elev_high_meters=_optional_float(payload.get("elev_high")),
                elev_low_meters=_optional_float(payload.get("elev_low")),
                average_speed_mps=_optional_float(payload.get("average_speed")),
                max_speed_mps=_optional_float(payload.get("max_speed")),
                average_watts=_optional_float(payload.get("average_watts")),
                weighted_average_watts=_optional_float(
                    payload.get("weighted_average_watts")
                ),
                max_watts=_optional_int(payload.get("max_watts")),
                average_heartrate_bpm=_optional_float(
                    payload.get("average_heartrate")
                ),
                max_heartrate_bpm=_optional_float(payload.get("max_heartrate")),
                average_cadence_rpm=_optional_float(payload.get("average_cadence")),
                average_temp_celsius=_optional_float(payload.get("average_temp")),
                calories=_optional_float(payload.get("calories")),
                kilojoules=_optional_float(payload.get("kilojoules")),
                suffer_score=_optional_int(payload.get("suffer_score")),
                workout_type=_optional_int(payload.get("workout_type")),
                gear_id=_optional_string(payload.get("gear_id")),
                timezone=_optional_string(payload.get("timezone")),
                device_watts=_optional_bool(payload.get("device_watts")),
                has_heartrate=_optional_bool(payload.get("has_heartrate")),
                raw_data=dict(payload),
            )
        except (TypeError, ValueError) as exc:
            raise StravaAPIError("Strava returned invalid activity details") from exc


class StravaClient:
    """Read-only operations used by the agent; auth is supplied via a protocol."""

    api_base_url = "https://www.strava.com/api/v3"

    def __init__(
        self,
        authenticator: RequestAuthenticator,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self._authenticator = authenticator
        self._http = http_client if http_client is not None else httpx.Client(timeout=20.0)
        self._owns_http = http_client is None

    def list_activities(
        self,
        after: Optional[datetime] = None,
        before: Optional[datetime] = None,
        page: int = 1,
        per_page: int = 30,
    ) -> List[ActivitySummary]:
        if page < 1:
            raise ValueError("page must be at least 1")
        if per_page < 1 or per_page > 200:
            raise ValueError("per_page must be between 1 and 200")
        params = {"page": page, "per_page": per_page}
        if after is not None:
            params["after"] = _timestamp(after)
        if before is not None:
            params["before"] = _timestamp(before)
        if after is not None and before is not None and after >= before:
            raise ValueError("after must be earlier than before")

        payload = self._get("/athlete/activities", params=params)
        if not isinstance(payload, list):
            raise StravaAPIError("Strava returned an invalid activities response")
        return [ActivitySummary.from_payload(item) for item in payload]

    def get_activity(
        self, activity_id: int, include_all_efforts: bool = True
    ) -> ActivityDetails:
        if activity_id < 1:
            raise ValueError("activity_id must be a positive integer")
        payload = self._get(
            "/activities/{}".format(activity_id),
            params={"include_all_efforts": str(include_all_efforts).lower()},
        )
        if not isinstance(payload, dict):
            raise StravaAPIError("Strava returned an invalid activity response")
        return ActivityDetails.from_payload(payload)

    def get_activity_streams(
        self,
        activity_id: int,
        keys: Sequence[str] = DEFAULT_ACTIVITY_STREAM_KEYS,
    ) -> Mapping[str, Any]:
        """Return selected per-point time-series data for one activity."""
        if activity_id < 1:
            raise ValueError("activity_id must be a positive integer")
        if not keys or any(not key for key in keys):
            raise ValueError("at least one non-empty stream key is required")
        payload = self._get(
            "/activities/{}/streams".format(activity_id),
            params={"keys": ",".join(keys), "key_by_type": "true"},
        )
        if not isinstance(payload, dict):
            raise StravaAPIError("Strava returned an invalid activity streams response")
        return payload

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "StravaClient":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _get(self, path: str, params: Optional[dict] = None):
        try:
            response = self._http.get(
                "{}{}".format(self.api_base_url, path),
                params=params,
                headers=self._authenticator.auth_headers(),
            )
        except httpx.RequestError as exc:
            raise StravaAPIError("Could not reach Strava's API") from exc
        if response.is_error:
            raise StravaAPIError(
                "Strava API returned HTTP {}".format(response.status_code)
            )
        try:
            return response.json()
        except ValueError as exc:
            raise StravaAPIError("Strava returned invalid JSON") from exc


def _timestamp(value: datetime) -> int:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("date filters must include a timezone")
    return int(value.timestamp())


def _optional_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    return float(value)


def _optional_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    return int(value)


def _optional_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    return bool(value)


def _optional_string(value: Any) -> Optional[str]:
    if value is None:
        return None
    return str(value)
