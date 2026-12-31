# Copyright © Michal Čihař <michal@weblate.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Filesystem finder for translations."""

from __future__ import annotations

import errno
import operator
import os
import re
from bisect import bisect_left
from fnmatch import translate
from itertools import groupby
from os import scandir
from pathlib import Path, PurePath
from stat import S_ISREG
from sys import maxunicode, version_info
from typing import TYPE_CHECKING, overload

from translation_finder._paths import (
    DirectoryRecord,
    DiscoveryPath,
    FileRecord,
    PathKey,
    absolute_path,
    path_key,
)
from translation_finder._paths import (
    relative_path as materialize_relative_path,
)
from translation_finder.discovery.result import DiscoveryLimit

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
    from io import FileIO, TextIOWrapper

    from _typeshed import OpenBinaryMode, OpenTextMode

EXCLUDES = {
    ".git",
    ".hg",
    ".eggs",
    "*.egg-info",
    "*.swp",
    "__pycache__",
    "__MACOSX",
    ".DS_Store",
    ".deps",
    ".venv",
    ".env",
    ".github",
    "build",
    "dist",
    "node_modules",
    ".*_cache",
}


def _compile_excludes(*, windows: bool) -> Callable[[str], re.Match[str] | None]:
    """Compile basename exclusions with the native pathlib case rules."""
    # Windows pathlib used lowercasing before Python 3.12, which differs from
    # re.IGNORECASE for names containing characters such as the dotless i.
    lowercase = windows and version_info < (3, 12)
    flags = re.IGNORECASE if windows and not lowercase else 0
    patterns = (
        pattern.lower() if lowercase else pattern for pattern in sorted(EXCLUDES)
    )
    match = re.compile(
        "|".join(translate(pattern) for pattern in patterns), flags
    ).match
    if lowercase:
        return lambda name: match(name.lower())
    return match


def escape_mask(mask: str) -> str:
    """Escape fnmatch syntax so only * acts as a wildcard."""
    return mask.replace("[", "[[]").replace("?", "[?]")


def lc_convert(relative_path: str, relative: PurePath) -> tuple[str, str, PurePath]:
    """Convert path to lower case and extract directory and filename from it."""
    lower = relative_path.lower()
    try:
        directory, filename = lower.rsplit("/", 1)
    except ValueError:
        directory, filename = "", lower
    return directory, filename, relative


PathListItem = tuple[PurePath, PurePath, str]
PathListType = list[PathListItem]
PathMockType = tuple[PathListType, PathListType]
CollectedFile = tuple[DiscoveryPath, DiscoveryPath, str]
LowerRecordItem = tuple[str, str, DiscoveryPath]
LowerPathListItem = tuple[str, str, PurePath]
FileMatchItem = tuple[str, DiscoveryPath]

DEFAULT_MAX_FILES = 100_000
DEFAULT_MAX_DIRS = 20_000
DEFAULT_MAX_DEPTH = 64
DEFAULT_MAX_ENTRIES = 150_000
DEFAULT_MAX_PATH_LENGTH = 4096
DEFAULT_MAX_MATCH_CHECKS = 65_536
DEFAULT_MAX_PATH_BYTES = 64 * 1024 * 1024


class _StarMatcher:
    """Match masks containing * with literal substring searches."""

    def __init__(self, mask: str) -> None:
        parts = os.path.normcase(mask).split("*")
        self.prefix = parts[0]
        self.suffix = parts[-1]
        self.segments = tuple(part for part in parts[1:-1] if part)
        self.min_length = sum(map(len, parts))

    def matches(self, path: str) -> bool:
        """Match a whole path, allowing stars to span directory separators."""
        path = os.path.normcase(path)
        if (
            len(path) < self.min_length
            or not path.startswith(self.prefix)
            or not path.endswith(self.suffix)
        ):
            return False

        position = len(self.prefix)
        end = len(path) - len(self.suffix)
        for segment in self.segments:
            # Reserve the suffix and consume each segment without overlap.
            found = path.find(segment, position, end)
            if found == -1:
                return False
            position = found + len(segment)
        return True


class MatchBudget:
    """Bound wildcard candidate evaluations for best-effort matching."""

    def __init__(self, candidates: int | None) -> None:
        self.remaining = candidates
        self.truncated = False

    def consume(self) -> bool:
        """Consume one match evaluation when capacity remains."""
        if self.remaining is None:
            return True
        if self.remaining <= 0:
            self.truncated = True
            return False
        self.remaining -= 1
        return True


class Finder:
    """Finder for files which might be considered translations."""

    def __init__(  # ruff: ignore[too-many-parameters]
        self,
        root: PurePath | str,
        mock: PathMockType | None = None,
        *,
        max_files: int | None = DEFAULT_MAX_FILES,
        max_dirs: int | None = DEFAULT_MAX_DIRS,
        max_depth: int | None = DEFAULT_MAX_DEPTH,
        max_entries: int | None = DEFAULT_MAX_ENTRIES,
        max_path_length: int | None = DEFAULT_MAX_PATH_LENGTH,
        max_match_checks: int | None = DEFAULT_MAX_MATCH_CHECKS,
        max_path_bytes: int | None = DEFAULT_MAX_PATH_BYTES,
    ) -> None:
        for name, value in (
            ("max_files", max_files),
            ("max_dirs", max_dirs),
            ("max_depth", max_depth),
            ("max_entries", max_entries),
            ("max_path_length", max_path_length),
            ("max_match_checks", max_match_checks),
            ("max_path_bytes", max_path_bytes),
        ):
            if value is not None and value < 0:
                msg = f"{name} must be nonnegative or None"
                raise ValueError(msg)
        if not isinstance(root, PurePath):
            root = Path(root)
        self.root = root
        self.is_mock = mock is not None
        self.max_files = max_files
        self.max_dirs = max_dirs
        self.max_depth = max_depth
        self.max_entries = max_entries
        self.max_path_length = max_path_length
        self.max_path_bytes = max_path_bytes
        self._path_bytes = 0
        self._entries_seen = 0
        self._walk_limit_reasons: set[DiscoveryLimit] = set()
        self.match_budget = MatchBudget(max_match_checks)
        self._excluded_name = _compile_excludes(windows=os.name == "nt")
        if mock is None:
            files: list[CollectedFile] = []
            self.dirnames: set[str] = set()
            self._walk(root, files, self.dirnames)
        else:
            mock_files, dirs = self._limit_mock(mock)
            self.dirnames = {text for _, _, text in dirs}
            files = [
                (absolute, relative, text) for absolute, relative, text in mock_files
            ]
        self._index_paths(files)

    def _index_paths(self, files: Sequence[CollectedFile]) -> None:
        """Build lookup indexes from the bounded path collection."""
        # For the has_file/has_dir
        self.filenames = {relative_path for absolute, relative, relative_path in files}
        # Needed for filter_files
        self._lc_files: list[LowerRecordItem] = []
        directories: dict[str, str] = {}
        for _absolute, relative, relative_path in files:
            if isinstance(relative, FileRecord):
                directory = relative.directory.lower_text
                filename = relative.name.lower()
                if filename == relative.name:
                    filename = relative.name
            else:
                directory, filename, _path = lc_convert(relative_path, relative)
            # Share repeated directory text without retaining a global cache.
            directory = directories.setdefault(directory, directory)
            self._lc_files.append((directory, filename, relative))
        del directories
        self._lc_files.sort(key=operator.itemgetter(slice(2)))
        self._lc_files_by_name: dict[str, list[LowerRecordItem]] = {}
        self._lc_files_by_suffix: dict[str, list[LowerRecordItem]] = {}
        for lc_item in self._lc_files:
            filename = lc_item[1]
            self._lc_files_by_name.setdefault(filename, []).append(lc_item)
            if suffix := self.get_suffix(filename):
                self._lc_files_by_suffix.setdefault(suffix, []).append(lc_item)
        # Needed for open
        self._absolutes = {
            relative_path: absolute for absolute, relative, relative_path in files
        }
        # Needed for mask_matches
        self._files = [
            (relative_path, relative) for absolute, relative, relative_path in files
        ]
        self._files.sort(key=operator.itemgetter(0))
        self._files_by_path = dict(self._files)
        self._mask_matches_cache: dict[str, tuple[DiscoveryPath, ...]] = {}
        self._wildcard_paths_indexed = False

    def _index_wildcard_paths(self) -> None:
        """Build the indexes used by wildcard path queries."""
        self._files_by_name: dict[str, list[FileMatchItem]] = {}
        for file_item in self._files:
            relative_path = file_item[0]
            reference = file_item[1]
            filename = (
                reference.name
                if isinstance(reference, FileRecord)
                else relative_path.rsplit("/", 1)[-1]
            )
            self._files_by_name.setdefault(filename, []).append(file_item)
        self._component_ranges = self._index_directory_components()
        self._component_counts = {
            component: sum(map(len, ranges))
            for component, ranges in self._component_ranges.items()
        }
        self._files_by_normalized_path = sorted(
            self._files,
            key=lambda item: (self._normalized_path(item), item[0]),
        )
        self._file_paths = [
            self._normalized_path(item) for item in self._files_by_normalized_path
        ]
        self._files_by_reversed_filename = sorted(
            self._files,
            key=lambda item: (
                os.path.normcase(item[0].rsplit("/", 1)[-1])[::-1],
                item[0],
            ),
        )
        self._reversed_file_names = [
            os.path.normcase(item[0].rsplit("/", 1)[-1])[::-1]
            for item in self._files_by_reversed_filename
        ]
        self._wildcard_paths_indexed = True

    def _index_directory_components(self) -> dict[str, list[range]]:
        """Store sorted file ranges for literal directory components."""
        ranges: dict[str, list[range]] = {}
        starts: dict[str, int] = {}
        position = 0
        for directory, group in groupby(
            self._files, key=lambda item: item[0].rpartition("/")[0]
        ):
            components = {os.path.normcase(part) for part in directory.split("/")}
            for part in starts.keys() - components:
                ranges.setdefault(part, []).append(range(starts.pop(part), position))
            for part in components - starts.keys():
                starts[part] = position
            position += sum(1 for _ in group)
        for part, start in starts.items():
            ranges.setdefault(part, []).append(range(start, position))
        return ranges

    @property
    def limit_reasons(self) -> frozenset[DiscoveryLimit]:
        """Limits that may have left this Finder's results incomplete."""
        reasons = self._walk_limit_reasons.copy()
        if self.match_budget.truncated:
            reasons.add(DiscoveryLimit.MATCH_CHECKS)
        return frozenset(reasons)

    def _consume_entry(self) -> bool:
        """Count an entry before applying exclusions or type filters."""
        if self.max_entries is not None and self._entries_seen >= self.max_entries:
            self._walk_limit_reasons.add(DiscoveryLimit.ENTRIES)
            return False
        self._entries_seen += 1
        return True

    def _path_length_allowed(self, path: str) -> bool:
        """Check and report the configured relative path length limit."""
        if self.max_path_length is not None and len(path) > self.max_path_length:
            self._walk_limit_reasons.add(DiscoveryLimit.PATH_LENGTH)
            return False
        return True

    def _limit_mock(self, mock: PathMockType) -> PathMockType:
        """Apply the same indexing bounds to supplied file listings."""
        files: PathListType = []
        dirs: PathListType = []
        for absolute, relative, path in mock[1]:
            if not self._consume_entry():
                return files, dirs
            if "*" in path or not self._path_length_allowed(path):
                continue
            if self.max_depth is not None and path.count("/") + 1 > self.max_depth:
                self._walk_limit_reasons.add(DiscoveryLimit.DEPTH)
                continue
            if self.max_dirs is not None and len(dirs) >= self.max_dirs:
                self._walk_limit_reasons.add(DiscoveryLimit.DIRS)
                return files, dirs
            if not self._consume_path_bytes(path):
                return files, dirs
            dirs.append((absolute, relative, path))
        for absolute, relative, path in mock[0]:
            if not self._consume_entry():
                break
            if "*" in path or not self._path_length_allowed(path):
                continue
            if self.max_depth is not None and path.count("/") > self.max_depth:
                self._walk_limit_reasons.add(DiscoveryLimit.DEPTH)
                continue
            if self.max_files is not None and len(files) >= self.max_files:
                self._walk_limit_reasons.add(DiscoveryLimit.FILES)
                break
            if not self._consume_path_bytes(path):
                break
            files.append((absolute, relative, path))
        return files, dirs

    def _consume_path_bytes(self, path: str) -> bool:
        """Bound retained relative path text before building lookup indexes."""
        if self.max_path_bytes is None:
            return True
        # Surrogates can occur in filesystem names which could not be decoded.
        size = len(path.encode("utf-8", errors="surrogatepass"))
        if self._path_bytes + size > self.max_path_bytes:
            self._walk_limit_reasons.add(DiscoveryLimit.PATH_BYTES)
            return False
        self._path_bytes += size
        return True

    @staticmethod
    def get_suffix(filename: str) -> str | None:
        """Return the final file suffix usable for candidate narrowing."""
        dot_position = filename.rfind(".")
        if dot_position == -1 or dot_position == len(filename) - 1:
            return None
        return filename[dot_position:]

    @staticmethod
    def has_glob_magic(pattern: str, magic: str = "*") -> bool:
        """Check whether pattern contains glob wildcards."""
        return any(char in pattern for char in magic)

    @classmethod
    def glob_suffix_candidate(cls, pattern: str, magic: str = "*") -> str | None:
        """Return a safe suffix candidate for a glob pattern."""
        last_magic = max((pattern.rfind(char) for char in magic), default=-1)
        if last_magic == -1:
            return cls.get_suffix(pattern.lower())
        tail = pattern[last_magic + 1 :]
        return cls.get_suffix(tail.lower())

    @classmethod
    def mask_candidates(
        cls, masks: tuple[str, ...]
    ) -> tuple[set[str], set[str]] | None:
        """Return indexed filename candidates for masks with * wildcards."""
        names: set[str] = set()
        suffixes: set[str] = set()
        for mask in masks:
            filename = mask.rsplit("/", 1)[-1]
            if not cls.has_glob_magic(filename):
                names.add(filename.lower())
                continue
            if suffix := cls.glob_suffix_candidate(filename):
                suffixes.add(suffix)
                continue
            return None

        return names, suffixes

    def process_path(self, path: PurePath) -> tuple[PurePath, PurePath, str]:
        """Convert path to relative path."""
        relative = path.relative_to(self.root)
        return (path, relative, relative.as_posix())

    def list_files(
        self, root: PurePath, files: list[CollectedFile], dirs: PathListType
    ) -> None:
        """
        List files and dirs in a path.

        It skips excluded files.
        """
        self._walk(root, files, dirs)

    def _walk(
        self, root: PurePath, files: list[CollectedFile], dirs: set[str] | PathListType
    ) -> None:
        pending = [("", 0)]
        while pending:
            parent_text, depth = pending.pop()
            current = Path(root, parent_text)
            child_dirs: list[tuple[str, int]] = []
            try:
                complete = self._list_directory(
                    current,
                    parent_text,
                    files,
                    dirs,
                    child_dirs,
                    depth=depth,
                )
            except OSError:
                if depth == 0:
                    raise
                continue
            if not complete:
                break
            pending.extend(reversed(child_dirs))

    def _list_directory(  # ruff: ignore[too-many-parameters,too-many-branches]
        self,
        root: PurePath,
        parent_text: str,
        files: list[CollectedFile],
        dirs: set[str] | PathListType,
        child_dirs: list[tuple[str, int]],
        *,
        depth: int,
    ) -> bool:
        """List entries in a single directory."""
        directory = None
        prefix = f"{parent_text}/" if parent_text else ""
        with scandir(root) as matches:
            for match in matches:
                if not self._consume_entry():
                    return False
                if match.is_symlink():
                    continue
                is_dir = match.is_dir(follow_symlinks=False)
                # File masks cannot represent a literal asterisk.
                if "*" in match.name or self._excluded_name(match.name):
                    continue
                if is_dir:
                    relative_path = prefix + match.name
                    if not self._path_length_allowed(relative_path):
                        continue
                    if self.max_depth is not None and depth >= self.max_depth:
                        self._walk_limit_reasons.add(DiscoveryLimit.DEPTH)
                        continue
                    if self.max_dirs is not None and len(dirs) >= self.max_dirs:
                        self._walk_limit_reasons.add(DiscoveryLimit.DIRS)
                        return False
                    if not self._consume_path_bytes(relative_path):
                        return False
                    if isinstance(dirs, set):
                        dirs.add(relative_path)
                    else:
                        dirs.append(
                            (Path(root, match.name), Path(relative_path), relative_path)
                        )
                    child_dirs.append((relative_path, depth + 1))
                elif match.is_file(follow_symlinks=False):
                    if self.max_files is not None and len(files) >= self.max_files:
                        self._walk_limit_reasons.add(DiscoveryLimit.FILES)
                        return False
                    relative_path = prefix + match.name
                    if not self._path_length_allowed(relative_path):
                        continue
                    if not self._consume_path_bytes(relative_path):
                        return False
                    if directory is None:
                        directory = DirectoryRecord(
                            root, Path(parent_text), parent_text
                        )
                    record = FileRecord(directory, match.name, relative_path)
                    files.append((record, record, relative_path))
        return True

    def has_file(self, name: str) -> bool:
        """Check whether file exists."""
        return name in self.filenames

    def has_dir(self, name: str) -> bool:
        """Check whether dir exists."""
        return name in self.dirnames

    @staticmethod
    def _prefix_range(keys: list[str], prefix: str) -> tuple[int, int]:
        """Return the slice containing strings which start with prefix."""
        start = bisect_left(keys, prefix)
        for position in range(len(prefix) - 1, -1, -1):
            codepoint = ord(prefix[position])
            if codepoint < maxunicode:
                successor = f"{prefix[:position]}{chr(codepoint + 1)}"
                return start, bisect_left(keys, successor)
        return start, len(keys)

    def _mask_candidates(self, mask: str) -> Iterator[FileMatchItem]:
        """Return the narrowest indexed candidates for a wildcard mask."""
        if not self._wildcard_paths_indexed:
            self._index_wildcard_paths()
        options: list[tuple[int, Iterator[FileMatchItem]]] = []

        def add(items: list[FileMatchItem], positions: range) -> None:
            options.append((len(positions), map(items.__getitem__, positions)))

        filename = mask.rsplit("/", 1)[-1]
        if "*" not in filename:
            items = self._files_by_name.get(filename, [])
            options.append((len(items), iter(items)))

        if path_prefix := mask.split("*", 1)[0]:
            start, end = self._prefix_range(
                self._file_paths, os.path.normcase(path_prefix)
            )
            add(self._files_by_normalized_path, range(start, end))

        # A basename prefix cannot narrow candidates: * can span /, leaving
        # the literal prefix in a directory rather than in the basename.
        if filename_suffix := filename.rsplit("*", 1)[-1]:
            start, end = self._prefix_range(
                self._reversed_file_names, os.path.normcase(filename_suffix)[::-1]
            )
            add(self._files_by_reversed_filename, range(start, end))

        for component in mask.split("/")[:-1]:
            if "*" not in component:
                key = os.path.normcase(component)
                ranges = self._component_ranges.get(key, ())
                options.append(
                    (
                        self._component_counts.get(key, 0),
                        (self._files[index] for span in ranges for index in span),
                    )
                )

        if not options:
            return iter(self._files)
        return min(options, key=operator.itemgetter(0))[1]

    @staticmethod
    def _normalized_path(item: FileMatchItem) -> str:
        """Reuse the normalized record text in the prefix index."""
        reference = item[1]
        return (
            reference.normalized_text
            if isinstance(reference, FileRecord)
            else os.path.normcase(item[0])
        )

    def mask_matches(
        self, mask: str, *, budget: MatchBudget | None = None
    ) -> Generator[PurePath]:
        """Match relative paths, materializing only paths requested by callers."""
        for reference in self._mask_records(mask, budget=budget):
            yield materialize_relative_path(reference)

    def get_lc_candidates(
        self,
        candidate_names: Iterable[str] | None,
        candidate_suffixes: Iterable[str] | None,
    ) -> list[LowerPathListItem]:
        """Return lowercase candidates with their original relative paths."""
        return [
            (directory, filename, materialize_relative_path(reference))
            for directory, filename, reference in self._get_lc_records(
                candidate_names, candidate_suffixes
            )
        ]

    def filter_masks(
        self, masks: str | Iterable[str], dirglob: str | None = None
    ) -> Generator[PurePath]:
        """Filter basenames with * wildcards and an optional directory regex."""
        for reference in self._filter_mask_records(masks, dirglob):
            yield materialize_relative_path(reference)

    def filter_files(
        self,
        fileglob: str,
        dirglob: str | None = None,
        *,
        candidate_names: Iterable[str] | None = None,
        candidate_suffixes: Iterable[str] | None = None,
    ) -> Generator[PurePath]:
        """Filter lowercase names by regex and return relative paths."""
        for reference in self._filter_file_records(
            fileglob,
            dirglob,
            candidate_names=candidate_names,
            candidate_suffixes=candidate_suffixes,
        ):
            yield materialize_relative_path(reference)

    def _mask_records(
        self, mask: str, *, budget: MatchBudget | None = None
    ) -> Generator[DiscoveryPath]:
        """Match relative paths with * wildcards and all other characters literal."""
        if budget is None:
            budget = self.match_budget
        if mask in self._mask_matches_cache:
            yield from self._mask_matches_cache[mask]
            return

        result: tuple[DiscoveryPath, ...]
        if "*" not in mask:
            match = self._files_by_path.get(mask)
            result = (match,) if match is not None else ()
        else:
            candidates = self._mask_candidates(mask)
            matcher = _StarMatcher(mask)
            matches = []
            complete = True
            for item in candidates:
                if not budget.consume():
                    complete = False
                    break
                if matcher.matches(item[0]):
                    matches.append(item)
            matches.sort(key=operator.itemgetter(0))
            result = tuple(item[1] for item in matches)

            if not complete:
                yield from result
                return

        self._mask_matches_cache[mask] = result
        yield from result

    def _get_lc_records(
        self,
        candidate_names: Iterable[str] | None,
        candidate_suffixes: Iterable[str] | None,
    ) -> list[LowerRecordItem]:
        """Return lowercase file candidates narrowed by filename hints."""
        if candidate_names is None and candidate_suffixes is None:
            return self._lc_files

        candidates: dict[PathKey, LowerRecordItem] = {}
        if candidate_names is not None:
            for name in candidate_names:
                for item in self._lc_files_by_name.get(name.lower(), ()):
                    candidates[path_key(item[2])] = item
        if candidate_suffixes is not None:
            for suffix in candidate_suffixes:
                for item in self._lc_files_by_suffix.get(suffix.lower(), ()):
                    candidates[path_key(item[2])] = item

        result = list(candidates.values())
        result.sort(key=operator.itemgetter(slice(2)))
        return result

    def _filter_mask_records(
        self,
        masks: str | Iterable[str],
        dirglob: str | None = None,
    ) -> Generator[DiscoveryPath]:
        """
        Filter lowercase basenames with only * acting as a wildcard.

        Masks containing ``/`` raise ValueError when the generator is iterated.
        Use dirglob for a separate directory regex, or mask_matches() for
        relative-path masks with its distinct case rules.
        """
        masks = (masks,) if isinstance(masks, str) else tuple(masks)
        for mask in masks:
            if "/" in mask:
                msg = f"filter_masks() accepts basename patterns only: {mask!r} contains '/'"
                raise ValueError(msg)
        if not masks:
            return

        candidates = self.mask_candidates(masks)
        if candidates is None:
            candidate_names = candidate_suffixes = None
        else:
            candidate_names, candidate_suffixes = candidates

        yield from self._filter_file_records(
            "|".join(translate(escape_mask(mask)) for mask in masks),
            dirglob,
            candidate_names=candidate_names,
            candidate_suffixes=candidate_suffixes,
        )

    def _filter_file_records(
        self,
        fileglob: str,
        dirglob: str | None = None,
        *,
        candidate_names: Iterable[str] | None = None,
        candidate_suffixes: Iterable[str] | None = None,
    ) -> Generator[DiscoveryPath]:
        """Filter lowercase file names against glob."""
        fileglob_re = re.compile(fileglob)
        dirglob_re = re.compile(dirglob) if dirglob else None
        for directory, filename, path in self._get_lc_records(
            candidate_names,
            candidate_suffixes,
        ):
            if dirglob_re:
                if not self.match_budget.consume():
                    break
                if not dirglob_re.fullmatch(directory):
                    continue

            if not self.match_budget.consume():
                break
            if fileglob_re.fullmatch(filename):
                yield path

    @overload
    def open(self, path: DiscoveryPath, mode: OpenTextMode = "r") -> TextIOWrapper: ...
    @overload
    def open(self, path: DiscoveryPath, mode: OpenBinaryMode) -> FileIO: ...
    def open(self, path, mode="r"):
        """Open file from the finder."""
        path_obj = absolute_path(self._absolutes[path.as_posix()])
        if not isinstance(path_obj, Path):
            msg = "Not a real file"
            raise TypeError(msg)
        return open(path_obj, mode=mode, opener=self._open_regular_file)

    @staticmethod
    def _open_regular_file(path: str, flags: int) -> int:
        """Open without blocking on FIFOs and validate before reading."""
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if not nofollow and not S_ISREG(os.lstat(path).st_mode):
            raise OSError(errno.EINVAL, "Not a regular file", path)
        descriptor = os.open(path, flags | nofollow | getattr(os, "O_NONBLOCK", 0))
        try:
            mode = os.fstat(descriptor).st_mode
        except BaseException:
            os.close(descriptor)
            raise
        if not S_ISREG(mode):
            os.close(descriptor)
            raise OSError(errno.EINVAL, "Not a regular file", path)
        return descriptor
