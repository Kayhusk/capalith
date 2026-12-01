class RankingUnavailable(Exception):
    """A safe, non-sensitive reason to use the local ranking."""


class RankingOutputLimit(RankingUnavailable):
    """Worker output overflow; the public ranking fallback reason remains provider_error."""
