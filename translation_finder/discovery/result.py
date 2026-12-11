# Copyright © Michal Čihař <michal@weblate.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Discovery result class."""

from __future__ import annotations

from collections import UserDict
from dataclasses import dataclass, field
from enum import StrEnum
from functools import total_ordering
from typing import TYPE_CHECKING, NotRequired, TypedDict, cast

from translation_finder._paths import path_key

if TYPE_CHECKING:
    from collections.abc import Iterable

    from translation_finder._paths import DiscoveryPath, PathKey

FileFormatParams = dict[str, str | int | bool]


class DiscoveryLimit(StrEnum):
    """Resource limits which can make discovery results incomplete."""

    TRANSIFEX_INTERPOLATION = "transifex-interpolation"
    MASKS_PER_PATH = "masks-per-path"
    CANDIDATES = "candidates"
    RESULTS = "results"
    NEW_BASE_CHECKS = "new-base-checks"
    WILDCARD_CHECKS = "wildcard-checks"
    FILES = "files"
    DIRS = "dirs"
    DEPTH = "depth"
    ENTRIES = "entries"
    PATH_LENGTH = "path-length"
    PATH_BYTES = "path-bytes"
    MATCH_CHECKS = "match-checks"
    SNIFF_FILES = "sniff-files"
    SNIFF_BYTES = "sniff-bytes"


class ResultMeta(TypedDict):
    """Discovery result metadata."""

    priority: int
    file_format: NotRequired[str]
    discovery: str
    origin: str | None


class ResultDict(TypedDict, total=False):
    """Discovery result content."""

    name: str
    filemask: str
    template: str
    file_format: str
    file_format_params: FileFormatParams
    intermediate: str
    language_regex: str
    new_base: str


@dataclass(init=False)
class DiscoveryCandidate:
    """Discovery result under construction with confirmed matching paths."""

    result: ResultDict
    paths: list[DiscoveryPath] = field(default_factory=list)
    hinted: bool = False
    _known_paths: set[PathKey] = field(init=False, repr=False)

    def __init__(
        self,
        result: ResultDict,
        paths: Iterable[DiscoveryPath] = (),
        *,
        hinted: bool = False,
    ) -> None:
        self.result = result
        self.paths = []
        self.hinted = hinted
        self._known_paths = set()
        self.merge_paths(paths)

    def merge_paths(self, paths: Iterable[DiscoveryPath]) -> None:
        """Append references while preserving path equality and insertion order."""
        for path in paths:
            key = path_key(path)
            if key not in self._known_paths:
                self.paths.append(path)
                self._known_paths.add(key)


@total_ordering
class DiscoveryResult(UserDict):
    """
    Discovery result class.

    Subclass of a dict with meta dict containing additional information.
    """

    __hash__ = None  # type: ignore[assignment]

    def __init__(self, data: ResultDict) -> None:
        super().__init__(data)
        self.meta: ResultMeta = {
            "priority": 0,
            "discovery": "",
            "origin": None,
        }

    @property
    def _sort_key(self) -> tuple[int, str]:
        return (self.meta["priority"], self.match["file_format"])

    @property
    def match(self) -> ResultDict:
        """Match data as a dictionary."""
        return cast("ResultDict", dict(self.data))

    def __lt__(self, other: object) -> bool:
        """Compare with other DiscoveryResult."""
        if not isinstance(other, DiscoveryResult):
            return NotImplemented
        return self._sort_key < other._sort_key

    def __eq__(self, other: object) -> bool:
        """
        Compare to other object and check meta if comparing to DiscoveryResult.

        This makes comparing to generic dict work.
        """
        return super().__eq__(other) and (
            self.meta == other.meta if isinstance(other, DiscoveryResult) else True
        )

    def __repr__(self) -> str:
        """Textual representation of the match."""
        return f"{self.match!r} [meta:{self.meta!r}]"

    def copy(self) -> DiscoveryResult:
        """Create a copy of the result."""
        result = DiscoveryResult(self.match)
        result.meta = self.meta.copy()
        return result


class DiscoveryResults(list[DiscoveryResult]):  # ruff: ignore[subclass-builtin]
    """List-compatible discovery results with run-level limit information."""

    def __init__(
        self,
        results: Iterable[DiscoveryResult] = (),
        *,
        limit_reasons: Iterable[DiscoveryLimit] = (),
        sniff_limit_reasons: Iterable[DiscoveryLimit] = (),
    ) -> None:
        super().__init__(results)
        self.limit_reasons = frozenset(limit_reasons)
        self.sniff_limit_reasons = frozenset(sniff_limit_reasons)

    @property
    def truncated(self) -> bool:
        """Whether a resource limit might have made results incomplete."""
        return bool(self.limit_reasons)
