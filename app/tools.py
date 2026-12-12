"""The tools. Twelve of them, each one GET on one Data API endpoint.

The brief's eight subjects — weather alerts, ZIP lookup, geocoding, holidays, VIN
decode, vehicle recalls, FX rates, tides — become twelve endpoints, because four of
them need a companion to be usable at all: an hourly forecast alongside the alerts,
`zip/search` for people who have a city and not a code, `fx/convert` alongside the
rate table, and the tide-station finder before tide predictions (predictions take a
NOAA station id you can only get from the station finder). Each tool maps to exactly one endpoint and does no work beyond parameter
checking and forwarding.

Every tool takes an optional `api_key`. It is optional only because the key may
instead arrive as an `Authorization: Bearer` header on the MCP connection, which
is where a client that can set headers should put it; the argument exists because
many clients cannot. Either way it is the caller's own free key — this server
holds none of its own.

Parameter order matters: `context` first (the SDK injects it and keeps it out of
the input schema), then the required arguments, then the optional ones. A default
on a required-looking argument would silently tell clients they may omit it.
"""
from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import Context
from pydantic import Field

from . import upstream

Key = Annotated[
    str | None,
    Field(description="Your Symlink Data API key. Free and instant, 100 requests a day, at "
                      "https://symlink.online/api#keyform. Optional only if your client sends "
                      "Authorization: Bearer <key> on the connection."),
]

STATE_DOC = "Two-letter U.S. state code, e.g. CO."
LAT_DOC = "Latitude in decimal degrees, e.g. 39.7392."
LON_DOC = "Longitude in decimal degrees, e.g. -104.9903."


def register(mcp) -> None:
    """Attach every tool to `mcp`. Called once from main.py."""

    @mcp.tool()
    async def weather_alerts(
        context: Context,
        state: Annotated[str | None, Field(description=STATE_DOC + " Or give lat and lon for one point.")] = None,
        lat: Annotated[float | None, Field(description=LAT_DOC)] = None,
        lon: Annotated[float | None, Field(description=LON_DOC)] = None,
        api_key: Key = None,
    ) -> str:
        """Active U.S. weather alerts from the National Weather Service.

        Pass a two-letter state for a whole state, or lat and lon for one point.
        Returns alert headlines, severity, urgency and the hours each one runs.
        """
        return await upstream.fetch(
            "weather_alerts", "/v1/weather/alerts", upstream.resolve_key(api_key, context.headers),
            {"state": state, "lat": lat, "lon": lon})

    @mcp.tool()
    async def weather_forecast(
        context: Context,
        lat: Annotated[float, Field(description=LAT_DOC)],
        lon: Annotated[float, Field(description=LON_DOC)],
        api_key: Key = None,
        hours: Annotated[int | None, Field(description="Hours ahead, 1 to 240.", ge=1, le=240)] = None,
        units: Annotated[str | None, Field(description="metric (degrees C, mm, hPa) or us (degrees F, inches, inHg).")] = None,
        model: Annotated[str | None, Field(description="Which model to use. auto, the default, picks HRRR inside the U.S., else GFS, else MET Norway.")] = None,
        wind_unit: Annotated[str | None, Field(description="Wind speed unit: ms, kmh, mph or kn.")] = None,
    ) -> str:
        """Hourly point forecast from public weather models.

        Needs latitude and longitude — use the geocode tool to turn an address into
        them. Returns temperature, wind, precipitation and pressure per hour.
        """
        return await upstream.fetch(
            "weather_forecast", "/v1/weather/point", upstream.resolve_key(api_key, context.headers),
            {"lat": lat, "lon": lon, "hours": hours, "units": units, "model": model,
             "wind_unit": wind_unit})

    @mcp.tool()
    async def zip_lookup(
        context: Context,
        zip: Annotated[str | int, Field(description="Five-digit U.S. ZIP code, e.g. 80202.")],
        api_key: Key = None,
    ) -> str:
        """Turn a ZIP code into city, state, county and centre coordinates. Source: GeoNames."""
        return await upstream.fetch(
            "zip_lookup", f"/v1/zip/{upstream.segment(zip, r'[0-9]{5}', 'ZIP code')}",
            upstream.resolve_key(api_key, context.headers))

    @mcp.tool()
    async def zip_search(
        context: Context,
        city: Annotated[str, Field(description="City name, e.g. Boulder.")],
        api_key: Key = None,
        state: Annotated[str | None, Field(description=STATE_DOC)] = None,
        limit: Annotated[int | None, Field(description="Most results to return.", ge=1, le=50)] = None,
    ) -> str:
        """Find every ZIP code that serves a city."""
        return await upstream.fetch(
            "zip_search", "/v1/zip/search", upstream.resolve_key(api_key, context.headers),
            {"city": city, "state": state, "limit": limit})

    @mcp.tool()
    async def geocode(
        context: Context,
        q: Annotated[str, Field(description="An address, a ZIP code or a place, e.g. "
                                            "'1600 Pennsylvania Ave NW Washington DC' or '80202'.")],
        api_key: Key = None,
        limit: Annotated[int | None, Field(description="Candidate addresses to return, up to 20.", ge=1, le=20)] = None,
    ) -> str:
        """Turn an address or place name into coordinates, plus county and Census tract.

        Use this before weather_forecast or tide_predictions, which take a lat and lon.
        """
        return await upstream.fetch(
            "geocode", "/v1/geocode", upstream.resolve_key(api_key, context.headers),
            {"q": q, "limit": limit})

    @mcp.tool()
    async def holidays(
        context: Context,
        country: Annotated[str | None, Field(description="Two-letter country code, e.g. US or DE. Default US.")] = "us",
        api_key: Key = None,
        year: Annotated[int | None, Field(description="Year, e.g. 2026. Default is this year.", ge=1970, le=2100)] = None,
    ) -> str:
        """Public holidays for a country, with dates and names. Default country is the US."""
        return await upstream.fetch(
            "holidays", f"/v1/holidays/{upstream.segment(country or 'us', r'[A-Za-z]{2}', 'Country code')}",
            upstream.resolve_key(api_key, context.headers), {"year": year})

    @mcp.tool()
    async def vin_decode(
        context: Context,
        vin: Annotated[str, Field(description="Vehicle Identification Number, 11 to 17 characters.")],
        api_key: Key = None,
    ) -> str:
        """Decode a VIN into make, model, year, body style, engine and plant. Source: NHTSA vPIC."""
        return await upstream.fetch(
            "vin_decode", f"/v1/vehicles/vin/{upstream.segment(vin, r'[A-Za-z0-9]{11,17}', 'VIN')}",
            upstream.resolve_key(api_key, context.headers))

    @mcp.tool()
    async def vehicle_recalls(
        context: Context,
        make: Annotated[str, Field(description="Vehicle make, e.g. honda.")],
        model: Annotated[str, Field(description="Vehicle model, e.g. accord.")],
        year: Annotated[int, Field(description="Model year, e.g. 2019.", ge=1900, le=2100)],
        api_key: Key = None,
    ) -> str:
        """Open recalls for a make, model and model year. Source: NHTSA."""
        return await upstream.fetch(
            "vehicle_recalls", "/v1/vehicles/recalls", upstream.resolve_key(api_key, context.headers),
            {"make": make, "model": model, "year": year})

    @mcp.tool()
    async def fx_rates(
        context: Context,
        api_key: Key = None,
        base: Annotated[str | None, Field(description="Three-letter currency code to price everything against, e.g. USD. Default is USD.")] = None,
    ) -> str:
        """Exchange rate table against one base currency. Source: ECB daily reference rates."""
        return await upstream.fetch(
            "fx_rates", "/v1/fx/latest", upstream.resolve_key(api_key, context.headers), {"base": base})

    @mcp.tool()
    async def fx_convert(
        context: Context,
        from_currency: Annotated[str, Field(description="Currency to convert from, e.g. USD.")],
        to_currency: Annotated[str, Field(description="Currency to convert to, e.g. JPY.")],
        api_key: Key = None,
        amount: Annotated[float | None, Field(description="Amount to convert. Default 1, which gives you the rate itself.")] = None,
    ) -> str:
        """Convert an amount between two currencies at the ECB reference rate."""
        return await upstream.fetch(
            "fx_convert", "/v1/fx/convert", upstream.resolve_key(api_key, context.headers),
            {"from": from_currency, "to": to_currency, "amount": amount})

    @mcp.tool()
    async def tide_stations(
        context: Context,
        lat: Annotated[float, Field(description=LAT_DOC)],
        lon: Annotated[float, Field(description=LON_DOC)],
        api_key: Key = None,
        limit: Annotated[int | None, Field(description="Nearest stations to return.", ge=1, le=20)] = None,
    ) -> str:
        """Nearest NOAA tide stations to a point, with their station ids.

        You need a station id before tide_predictions will work. Source: NOAA CO-OPS.
        """
        return await upstream.fetch(
            "tide_stations", "/v1/tides/stations", upstream.resolve_key(api_key, context.headers),
            {"lat": lat, "lon": lon, "limit": limit})

    @mcp.tool()
    async def tide_predictions(
        context: Context,
        station: Annotated[str | int, Field(description="NOAA station id, from tide_stations, e.g. 8419317.")],
        api_key: Key = None,
        date: Annotated[str | None, Field(description="First day as YYYY-MM-DD. Default today.")] = None,
        days: Annotated[int | None, Field(description="Days to predict.", ge=1, le=7)] = None,
        units: Annotated[str | None, Field(description="english (feet) or metric (metres).")] = None,
    ) -> str:
        """Tide highs and lows at a NOAA station. Find station ids with tide_stations first."""
        return await upstream.fetch(
            "tide_predictions", "/v1/tides/predictions", upstream.resolve_key(api_key, context.headers),
            {"station": upstream.segment(station, r"[A-Za-z0-9_-]{1,32}", "Station id"),
             "date": date, "days": days, "units": units})
