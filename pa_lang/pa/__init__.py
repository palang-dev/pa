"""Top-level Python fast lane (`import pa`) backed by compiled native LLVM kernels."""
from ._buffer import PaBoundaryError
from ._cache import cache_stats, clear_cache
from ._fastlane import filter, map, reduce
from ._lambda import PaLambdaError

__all__ = [
    "PaBoundaryError",
    "PaLambdaError",
    "cache_stats",
    "clear_cache",
    "filter",
    "map",
    "reduce",
]
