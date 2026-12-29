"""Neutral boundary for acquiring ATP ranking observations.

This module intentionally contains no provider URL, credential handling, or
domain/career-high rules.  It is the small contract a qualified provider will
implement after the source-qualification spike has received an explicit go.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


RANKING_SOURCE_ERROR_CODES = frozenset(
    {
        "ranking_source_blocked",
        "ranking_source_authentication",
        "ranking_source_rate_limited",
        "ranking_source_timeout",
        "ranking_source_schema_changed",
        "ranking_source_identity_mismatch",
        "ranking_source_incomplete",
        "ranking_source_coverage_truncated",
        "ranking_source_stale",
        "ranking_source_navigation",
        "ranking_source_redirect",
        "ranking_source_dependency",
        "ranking_source_future",
        "ranking_source_edition_invalid",
    }
)


class RankingSourceError(RuntimeError):
    """A safe-to-log source failure represented exclusively by a stable code."""

    def __init__(self, code: str) -> None:
        if code not in RANKING_SOURCE_ERROR_CODES:
            raise ValueError("invalid_ranking_source_error_code")
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, kw_only=True)
class RawDisciplineRanking:
    """Ranking values supplied by a provider before domain validation."""

    status: Literal["ranked", "unranked", "unavailable"]
    rank: int | None
    # ``None`` means the provider does not publish points (e.g. ITF); it is
    # distinct from ``0`` points and must never be inferred.
    points: int | None

    def __post_init__(self) -> None:
        if self.status not in {"ranked", "unranked", "unavailable"}:
            raise ValueError("invalid_ranking_status")
        if self.points is not None and (
            isinstance(self.points, bool) or not isinstance(self.points, int) or self.points < 0
        ):
            raise ValueError("invalid_ranking_points")
        if self.status == "ranked":
            if isinstance(self.rank, bool) or not isinstance(self.rank, int) or self.rank <= 0:
                raise ValueError("invalid_ranked_rank")
        elif self.status == "unavailable":
            if self.rank is not None or self.points is not None:
                raise ValueError("invalid_unavailable_ranking")
        elif self.rank is not None:
            raise ValueError("invalid_unranked_rank")


@dataclass(frozen=True, kw_only=True)
class RawRankingObservation:
    """Complete provider-supplied observation, without derived career highs."""

    source: str
    atp_id: str
    name: str
    ranking_date: str
    singles: RawDisciplineRanking
    doubles: RawDisciplineRanking
    # Optional, same-edition ITF result. Never an ATP rank.
    world_tennis_singles_rank: int | None = None


class RankingSource(Protocol):
    """Explicitly selected provider of one complete raw ranking observation."""

    name: str

    def fetch(self) -> RawRankingObservation: ...
