"""Cached application services for address resolution."""

from functools import lru_cache
from typing import Callable


class LocationService:
    def __init__(self, geocoder: Callable[[str], tuple[float, float]]):
        self.geocoder = geocoder

    @lru_cache(maxsize=256)
    def lookup(self, normalized_address: str) -> tuple[float, float]:
        """Cache successful lookups without occupying image render slots."""
        return self.geocoder(normalized_address)
