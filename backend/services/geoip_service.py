import asyncio
import logging
from typing import Dict, Optional
import requests

from backend.core.config import get_geoip_mode, is_geoip_enabled

logger = logging.getLogger(__name__)

_UNKNOWN_LOCATION: Dict[str, Optional[str]] = {
    "city": "Unknown",
    "country": "Unknown",
    "country_code": "??",
    "isp": "Unknown",
}


class GeoIPService:
    @staticmethod
    def _is_local_ip(ip_address: Optional[str]) -> bool:
        return not ip_address or ip_address in {"127.0.0.1", "::1", "localhost"}

    @staticmethod
    def get_location(ip_address: str) -> Dict[str, Optional[str]]:
        """
        Get geographic location for an IP address respecting GEOIP_MODE.
        Uses ip-api.com only when GEOIP_MODE is 'coarse' or 'full'.
        """
        if not is_geoip_enabled():
            return {"city": "Local", "country": "System", "country_code": "LOC", "isp": "Internal"}

        if GeoIPService._is_local_ip(ip_address):
            return {"city": "Local", "country": "System", "country_code": "LOC", "isp": "Internal"}

        mode = get_geoip_mode()
        if mode == "off":
            return dict(_UNKNOWN_LOCATION)

        try:
            # Note: In a production environment, you should use a paid service or local MaxMind DB
            response = requests.get(
                f"http://ip-api.com/json/{ip_address}?fields=status,message,country,countryCode,city,isp",
                timeout=2,
            )
            data = response.json()

            if data.get("status") == "success":
                if mode == "coarse":
                    return {
                        "city": "Unknown",
                        "country": data.get("country"),
                        "country_code": data.get("countryCode"),
                        "isp": "Unknown",
                    }
                return {
                    "city": data.get("city"),
                    "country": data.get("country"),
                    "country_code": data.get("countryCode"),
                    "isp": data.get("isp"),
                }
        except Exception as e:
            logger.error(f"GeoIP Lookup Failed for {ip_address}: {e}")

        return dict(_UNKNOWN_LOCATION)

    @staticmethod
    async def get_location_async(ip_address: str) -> Dict[str, Optional[str]]:
        """Non-blocking wrapper around GeoIPService.get_location."""
        if not is_geoip_enabled():
            return {"city": "Local", "country": "System", "country_code": "LOC", "isp": "Internal"}
        if GeoIPService._is_local_ip(ip_address):
            return {"city": "Local", "country": "System", "country_code": "LOC", "isp": "Internal"}
        if get_geoip_mode() == "off":
            return dict(_UNKNOWN_LOCATION)
        return await asyncio.to_thread(GeoIPService.get_location, ip_address)
