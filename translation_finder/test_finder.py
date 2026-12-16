# Copyright © Michal Čihař <michal@weblate.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later
# ruff: file-ignore[private-member-access]
"""File finder tests."""

import ntpath
import os
import pathlib
import posixpath
import socket
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import tempfile
from fnmatch import fnmatch, translate
from unittest import TestCase, skipUnless
from unittest.mock import patch

from ._paths import DirectoryRecord
from .discovery.result import DiscoveryLimit
from .finder import (
    EXCLUDES,
    CollectedFile,
    Finder,
    MatchBudget,
    PathListType,
    PathMockType,
    _compile_excludes,
    _StarMatcher,
)


class FinderTest(TestCase):  # ruff: ignore[too-many-public-methods]
    @staticmethod
    def get_finder(paths: list[str]) -> Finder:
        return Finder(
            pathlib.PurePath(),
            mock=(
                [
                    (
                        pathlib.PurePath(path),
                        pathlib.PurePath(path),
                        path,
                    )
                    for path in paths
                ],
                [],
            ),
        )

    def test_star_matcher(self) -> None:
        for mask, path, expected in (
            ("*", "", True),
            ("***", "a/b\nc", True),
            ("a*b", "ab", True),
            ("a*b", "a/b", True),
            ("a*b", "a\nb", True),
            ("a*b", "a", False),
            ("a*b", "xab", False),
            ("a*b", "abx", False),
            ("ab*bc", "abc", False),
            ("ab*bc", "abbc", True),
            ("*ab*bc", "abcx", False),
            ("*ab*bc", "abc", False),
            ("*ab*bc", "abxbc", True),
            ("*ab*bc*", "abcx", False),
            ("*ab*bc*", "abxbcy", True),
            ("a**b***c*", "axbyc", True),
            ("a**b***c*", "axcyb", False),
            ("*?.[ab]", "x?.[ab]", True),
            ("*?.[ab]", "x1.a", False),
            ("*é*漢*", "dé/漢字", True),
            ("*é*漢*", "漢é字", False),
        ):
            with self.subTest(mask=mask, path=path):
                self.assertEqual(_StarMatcher(mask).matches(path), expected)

    def test_star_matcher_normalization(self) -> None:
        for normcase, expected in (
            (posixpath.normcase, False),
            (ntpath.normcase, True),
        ):
            with (
                self.subTest(normcase=normcase),
                patch("translation_finder.finder.os.path.normcase", normcase),
            ):
                self.assertEqual(
                    _StarMatcher("LOCALE/*/é.po").matches("locale\\cs\\é.po"),
                    expected,
                )

    def test_star_matcher_long_literals(self) -> None:
        matcher = _StarMatcher(f"*{'ab' * 128}c*.po")
        self.assertFalse(matcher.matches(f"{'ab' * 512}.po"))
        self.assertTrue(matcher.matches(f"{'ab' * 512}c.po"))

    def test_init(self) -> None:
        finder = Finder(pathlib.Path(__file__).parent)
        self.assertNotEqual(finder._files, {})

    def test_lowercase_directory_sharing(self) -> None:
        finder = self.get_finder(
            [
                "Locale/Resources/Z.po",
                "locale/resources/a.PO",
                "other/b.po",
                "root.po",
                "second.po",
            ]
        )
        expected = [
            ("", "root.po", pathlib.PurePath("root.po")),
            ("", "second.po", pathlib.PurePath("second.po")),
            ("locale/resources", "a.po", pathlib.PurePath("locale/resources/a.PO")),
            ("locale/resources", "z.po", pathlib.PurePath("Locale/Resources/Z.po")),
            ("other", "b.po", pathlib.PurePath("other/b.po")),
        ]
        self.assertEqual(finder._lc_files, expected)
        self.assertIs(finder._lc_files[0][0], finder._lc_files[1][0])
        self.assertIs(finder._lc_files[2][0], finder._lc_files[3][0])
        self.assertEqual(finder.get_lc_candidates(None, [".po"]), expected)
        self.assertEqual(finder.get_lc_candidates(["A.PO"], None), [expected[2]])
        self.assertEqual(
            list(finder.filter_masks("*.po")), [item[2] for item in expected]
        )
        self.assertEqual(
            list(finder.filter_masks("*.po", dirglob="locale/resources")),
            [item[2] for item in expected[2:4]],
        )
        self.assertFalse(finder.limit_reasons)

    def test_find(self) -> None:
        finder = Finder(pathlib.Path(__file__).parent)
        result = list(finder.filter_files("test_finder.py"))
        self.assertEqual(len(result), 1)
        # Verify that the returned file is the expected test file
        self.assertIsInstance(result[0], pathlib.Path)
        expected_path = pathlib.Path("test_finder.py")
        self.assertEqual(result[0], expected_path)

    def test_filter_masks_exact_name(self) -> None:
        finder = self.get_finder(
            [
                "locale/cs/messages.json",
                "locale/en/messages.json",
                "locale/en/other.json",
                "locale/en/messages.po",
            ],
        )

        self.assertEqual(
            list(finder.filter_masks("messages.json")),
            [
                pathlib.PurePath("locale/cs/messages.json"),
                pathlib.PurePath("locale/en/messages.json"),
            ],
        )

    def test_filter_masks_suffix(self) -> None:
        finder = self.get_finder(
            [
                "locale/en/messages.po",
                "locale/cs/messages.po",
                "locale/en/messages.json",
            ],
        )

        self.assertEqual(
            list(finder.filter_masks("*.po")),
            [
                pathlib.PurePath("locale/cs/messages.po"),
                pathlib.PurePath("locale/en/messages.po"),
            ],
        )

    def test_filter_masks_empty(self) -> None:
        finder = self.get_finder(["locale/en/messages.po"])

        self.assertEqual(list(finder.filter_masks(())), [])

    def test_filter_masks_rejects_directory_masks(self) -> None:
        finder = self.get_finder(["po/cs.po", "po/sub/fr.po", "potx.po"])

        for mask in ("po/*.po", "*/*.po", "*/cs.po", "po/cs.po"):
            with self.subTest(mask=mask):
                matches = finder.filter_masks(mask)
                with self.assertRaises(ValueError) as error:
                    next(matches)
                self.assertIn("basename patterns only", str(error.exception))
                self.assertIn(repr(mask), str(error.exception))

    def test_filter_masks_validates_all_masks_before_matching(self) -> None:
        finder = self.get_finder(["po/cs.po"])
        finder.match_budget = MatchBudget(1)
        masks = iter(("*.po", "po/*.po"))

        with self.assertRaises(ValueError):
            next(finder.filter_masks(masks))

        self.assertEqual(finder.match_budget.remaining, 1)
        self.assertFalse(finder.limit_reasons)

    def test_filter_masks_directory_regex(self) -> None:
        finder = self.get_finder(["po/cs.po", "po/sub/fr.po", "potx.po"])

        self.assertEqual(
            list(finder.filter_masks("*.po", dirglob="po")),
            [pathlib.PurePath("po/cs.po")],
        )

    def test_glob_suffix_candidate_without_glob_magic(self) -> None:
        self.assertEqual(Finder.glob_suffix_candidate("messages.po"), ".po")

    def test_filter_files_candidate_hints_match_full_scan(self) -> None:
        finder = self.get_finder(
            [
                "locale/en/app.resx",
                "locale/cs/app.resx",
                "locale/de/app.resw",
                "locale/de/app.po",
            ],
        )

        expected = list(finder.filter_files(r".*\.res[xw]"))
        actual = list(
            finder.filter_files(
                r".*\.res[xw]",
                candidate_suffixes=(".resx", ".resw"),
            ),
        )

        self.assertEqual(actual, expected)

    def test_filter_files_uses_shared_match_budget(self) -> None:
        finder = self.get_finder(
            [
                "a/strings.xml",
                "b/strings.xml",
                "c/strings.xml",
            ]
        )
        finder.match_budget = MatchBudget(2)
        self.assertEqual(
            list(
                finder.filter_files(
                    r"strings\.xml",
                    r".*/values",
                    candidate_names=("strings.xml",),
                )
            ),
            [],
        )
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.MATCH_CHECKS})

        matching = self.get_finder(["app/values/strings.xml"])
        matching.match_budget = MatchBudget(2)
        self.assertEqual(
            list(
                matching.filter_files(
                    r"strings\.xml",
                    r".*/values",
                    candidate_names=("strings.xml",),
                )
            ),
            [pathlib.PurePath("app/values/strings.xml")],
        )
        self.assertFalse(matching.limit_reasons)
        self.assertEqual(
            list(matching.filter_files(r"strings\.xml")),
            [],
        )
        self.assertEqual(matching.limit_reasons, {DiscoveryLimit.MATCH_CHECKS})

    def test_filter_masks_multiple_selectors(self) -> None:
        finder = self.get_finder(
            [
                "locale/en/resources.resx",
                "locale/en/resources.resw",
                "locale/en/resources.resz",
            ],
        )

        self.assertEqual(
            list(finder.filter_masks(("resources.resx", "resources.resw"))),
            [
                pathlib.PurePath("locale/en/resources.resw"),
                pathlib.PurePath("locale/en/resources.resx"),
            ],
        )

    def test_filter_masks_fallback_matches_filter_files(self) -> None:
        finder = self.get_finder(["locale/messages", "locale/other"])

        self.assertEqual(
            list(finder.filter_masks("mess*")),
            list(finder.filter_files(translate("mess*"))),
        )

    def test_masks_use_only_star_as_wildcard(self) -> None:
        paths = [
            "data?.po",
            "data1.po",
            "[ab].po",
            "a.po",
            "b.po",
            "[ab.po",
            "data?-cs.po",
            "data1-cs.po",
            "[ab]-cs.po",
            "a-cs.po",
            "[ab-cs.po",
        ]
        for mask, expected in (
            ("data?.po", ["data?.po"]),
            ("[ab].po", ["[ab].po"]),
            ("[ab.po", ["[ab.po"]),
            ("data?-*.po", ["data?-cs.po"]),
            ("[ab]-*.po", ["[ab]-cs.po"]),
            ("[ab-*.po", ["[ab-cs.po"]),
            ("missing?.po", []),
            ("[missing].po", []),
        ):
            with self.subTest(mask=mask):
                finder = self.get_finder(paths)
                matches = [pathlib.PurePath(path) for path in expected]
                self.assertEqual(list(finder.mask_matches(mask)), matches)
                self.assertEqual(list(finder.filter_masks(mask)), matches)

    def test_mask_matches_uses_literal_question_and_bracket(self) -> None:
        finder = self.get_finder(
            [
                "locale/en?.json",
                "locale/en[1].json",
                "locale/enx.json",
            ],
        )

        self.assertEqual(
            list(finder.mask_matches("locale/en?.json")),
            [pathlib.PurePath("locale/en?.json")],
        )
        self.assertEqual(
            list(finder.mask_matches("locale/en[1].json")),
            [pathlib.PurePath("locale/en[1].json")],
        )

    def test_mask_matches_falls_back_for_suffixless_wildcard(self) -> None:
        finder = self.get_finder(
            [
                "locale/messages",
                "locale/messages.po",
                "other/messages",
            ],
        )

        self.assertEqual(
            list(finder.mask_matches("locale/*")),
            [
                pathlib.PurePath("locale/messages"),
                pathlib.PurePath("locale/messages.po"),
            ],
        )

    def test_mask_matches_wildcards_span_directories(self) -> None:
        paths = [
            "cs/v1.2.a/b.json",
            "en/v1.2.a/b.json",
            "en/v1.2.a.json",
            "en/app-x/y.json",
            "en/app-x.json",
            "cs/app-x/y.json",
            "en/unrelated.json",
            "en/v1.2.a/b.po",
            "en/app-?/y.json",
            "en/app-[x]/y.json",
        ]
        for mask in (
            "*/v1.2.*.json",
            "*/app-*",
            "en/app-*",
            "*/app-?*",
            "*/app-[x]*",
        ):
            with self.subTest(mask=mask):
                finder = self.get_finder(paths)
                escaped_mask = mask.replace("[", "[[]").replace("?", "[?]")
                expected = [
                    pathlib.PurePath(path)
                    for path in sorted(paths)
                    if fnmatch(path, escaped_mask)
                ]
                self.assertTrue(expected)
                self.assertEqual(list(finder.mask_matches(mask)), expected)
                self.assertIn(mask, finder._mask_matches_cache)
                self.assertEqual(list(finder.mask_matches(mask)), expected)
                self.assertEqual(finder.limit_reasons, frozenset())

    def test_mask_matches_caches_complete_matches(self) -> None:
        finder = self.get_finder(
            [
                "messages_cs.json",
                "messages_custom.json",
                "unrelated.json",
            ],
        )

        with patch.object(
            _StarMatcher, "matches", autospec=True, side_effect=_StarMatcher.matches
        ) as matches:
            expected = [
                pathlib.PurePath("messages_cs.json"),
                pathlib.PurePath("messages_custom.json"),
            ]
            self.assertEqual(list(finder.mask_matches("messages_*.json")), expected)
            self.assertEqual(list(finder.mask_matches("messages_*.json")), expected)

        self.assertEqual(matches.call_count, 2)

    def test_mask_matches_budget(self) -> None:
        finder = self.get_finder(
            [
                "locale/cs/messages.json",
                "locale/de/messages.json",
                "locale/en/messages.json",
            ],
        )
        budget = MatchBudget(2)

        with patch.object(
            _StarMatcher, "matches", autospec=True, side_effect=_StarMatcher.matches
        ) as matches:
            self.assertEqual(
                list(finder.mask_matches("*/messages.json", budget=budget)),
                [
                    pathlib.PurePath("locale/cs/messages.json"),
                    pathlib.PurePath("locale/de/messages.json"),
                ],
            )

        self.assertEqual(matches.call_count, 2)
        self.assertTrue(budget.truncated)
        self.assertNotIn("*/messages.json", finder._mask_matches_cache)
        self.assertEqual(
            list(finder.mask_matches("*/messages.json")),
            [
                pathlib.PurePath("locale/cs/messages.json"),
                pathlib.PurePath("locale/de/messages.json"),
                pathlib.PurePath("locale/en/messages.json"),
            ],
        )

        finder = self.get_finder(
            ["locale/cs/messages.json", "locale/en/messages.json"],
        )
        budget = MatchBudget(2)

        self.assertEqual(
            list(finder.mask_matches("*/messages.json", budget=budget)),
            [
                pathlib.PurePath("locale/cs/messages.json"),
                pathlib.PurePath("locale/en/messages.json"),
            ],
        )

        self.assertFalse(budget.truncated)
        self.assertIn("*/messages.json", finder._mask_matches_cache)

        finder = self.get_finder(["locale/en/messages.json"])
        budget = MatchBudget(0)

        self.assertEqual(
            list(finder.mask_matches("locale/en/messages.json", budget=budget)),
            [pathlib.PurePath("locale/en/messages.json")],
        )
        self.assertFalse(budget.truncated)

    def test_mask_matches_full_scan_fallback(self) -> None:
        finder = self.get_finder(["messages", "messages.json"])

        self.assertEqual(
            list(finder.mask_matches("*")),
            [pathlib.PurePath("messages"), pathlib.PurePath("messages.json")],
        )

    def test_mask_matches_max_unicode_prefix(self) -> None:
        prefix = chr(sys.maxunicode)
        finder = self.get_finder([f"{prefix}messages.json"])

        self.assertEqual(
            list(finder.mask_matches(f"{prefix}*")),
            [pathlib.PurePath(f"{prefix}messages.json")],
        )

    def test_unreadable_directories_are_skipped(self) -> None:
        class FakeEntry:
            def __init__(self, path: pathlib.Path) -> None:
                self.name = path.name

            @staticmethod
            def is_symlink() -> bool:
                return False

            @staticmethod
            def is_dir(*, follow_symlinks: bool = True) -> bool:
                return not follow_symlinks

        class FakeScandir:
            def __init__(self, entries: list[FakeEntry]) -> None:
                self.entries = entries

            def __enter__(self) -> list[FakeEntry]:
                return self.entries

            def __exit__(
                self,
                exc_type: object,
                exc_value: object,
                traceback: object,
            ) -> None:
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            blocked = root / "blocked"

            def fake_scandir(path: pathlib.Path) -> FakeScandir:
                if path == root:
                    return FakeScandir([FakeEntry(blocked)])
                raise OSError

            with patch("translation_finder.finder.scandir", side_effect=fake_scandir):
                finder = Finder(root)

        self.assertEqual(finder._files, [])
        self.assertEqual(finder.dirnames, {"blocked"})

    def test_directory_records_only_for_parents_of_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            parent = root / "locale"
            empty = parent / "empty"
            empty.mkdir(parents=True)
            (parent / "en.po").write_bytes(b"hello")
            (parent / "fr.po").touch()
            with patch(
                "translation_finder.finder.DirectoryRecord", wraps=DirectoryRecord
            ) as record:
                finder = Finder(root)
            record.assert_called_once_with(parent, pathlib.Path("locale"), "locale")
            self.assertTrue(finder.has_dir("locale/empty"))
            with finder.open(pathlib.Path("locale/en.po"), "rb") as handle:
                self.assertEqual(handle.read(), b"hello")

            files: list[CollectedFile] = []
            dirs: PathListType = []
            finder.list_files(root, files, dirs)
            self.assertEqual(
                dirs,
                [
                    (parent, pathlib.Path("locale"), "locale"),
                    (empty, pathlib.Path("locale/empty"), "locale/empty"),
                ],
            )
            self.assertCountEqual(
                [text for _, _, text in files], ["locale/en.po", "locale/fr.po"]
            )

    def test_deep_directories_are_scanned_iteratively(self) -> None:
        class FakeEntry:
            def __init__(self, path: pathlib.Path, *, is_dir: bool) -> None:
                self.name = path.name
                self._is_dir = is_dir

            @staticmethod
            def is_symlink() -> bool:
                return False

            def is_dir(self, *, follow_symlinks: bool = True) -> bool:
                return self._is_dir

            def is_file(self, *, follow_symlinks: bool = True) -> bool:
                return not self._is_dir

        class FakeScandir:
            def __init__(self, entries: list[FakeEntry]) -> None:
                self.entries = entries

            def __enter__(self) -> list[FakeEntry]:
                return self.entries

            def __exit__(
                self,
                exc_type: object,
                exc_value: object,
                traceback: object,
            ) -> None:
                return None

        root = pathlib.Path("root")
        depth = sys.getrecursionlimit() + 10

        def fake_scandir(path: pathlib.Path) -> FakeScandir:
            current_depth = len(path.parts) - len(root.parts)
            if current_depth < depth:
                return FakeScandir([FakeEntry(path / "d", is_dir=True)])
            return FakeScandir([FakeEntry(path / "messages.po", is_dir=False)])

        with (
            patch("translation_finder.finder.scandir", side_effect=fake_scandir),
            patch.object(
                Finder,
                "process_path",
                side_effect=AssertionError("relative paths should be carried"),
            ),
        ):
            finder = Finder(root, max_depth=None)

        deep_file = pathlib.Path(*(["d"] * depth), "messages.po").as_posix()
        self.assertEqual(len(finder.dirnames), depth)
        self.assertTrue(finder.has_file(deep_file))

    def test_file_and_entry_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            for name in ("a.po", "b.po", "c.po"):
                (root / name).touch()
            exact = Finder(root, max_files=3, max_entries=3)
            self.assertEqual(len(exact._files), 3)
            self.assertFalse(exact.limit_reasons)

            files = Finder(root, max_files=2)
            self.assertEqual(len(files._files), 2)
            self.assertEqual(files.limit_reasons, {DiscoveryLimit.FILES})

            entries = Finder(root, max_entries=2)
            self.assertEqual(len(entries._files), 2)
            self.assertEqual(entries.limit_reasons, {DiscoveryLimit.ENTRIES})

    def test_entry_limit_counts_excluded_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            for index in range(3):
                (root / f"excluded_{index}.swp").touch()
            finder = Finder(root, max_entries=2)
        self.assertEqual(finder._files, [])
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.ENTRIES})

    def test_exclusions_match_entry_names(self) -> None:
        names = (
            "messages.po",
            ".hidden.po",
            ".GIT",
            "MODULE.EGG-INFO",
            "draft.swp",
            "build",
            ".ruff_cache",
        )
        for path_class in (pathlib.PurePosixPath, pathlib.PureWindowsPath):
            for name in names:
                with self.subTest(path_class=path_class, name=name):
                    full_path = path_class("build", "nested", name)
                    entry_name = path_class(name)
                    self.assertEqual(
                        any(full_path.match(exclude) for exclude in EXCLUDES),
                        any(entry_name.match(exclude) for exclude in EXCLUDES),
                    )

    def test_compiled_exclusions(self) -> None:
        names = (
            ".git",
            ".hg",
            ".eggs",
            "module.egg-info",
            "draft.swp",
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
            ".ruff_cache",
            ".GIT",
            ".g\N{LATIN SMALL LETTER DOTLESS I}t",
            ".g\N{LATIN CAPITAL LETTER I WITH DOT ABOVE}t",
            ".dep\N{LATIN SMALL LETTER LONG S}",
            "bu\N{LATIN SMALL LETTER DOTLESS I}ld",
            "MODULE.EGG-INFO",
            "module\n.egg-info",
            ".hidden\n_cache",
            ".git\n",
            "catalog.po",
            ".hidden.po",
            "prefix.git",
            "draft.swpx",
            "build-suffix",
            "汉字.po",
        )
        for path_class, windows in (
            (pathlib.PurePosixPath, False),
            (pathlib.PureWindowsPath, True),
        ):
            match = _compile_excludes(windows=windows)
            for name in names:
                with self.subTest(path_class=path_class, name=name):
                    self.assertEqual(
                        bool(match(name)),
                        any(path_class(name).match(exclude) for exclude in EXCLUDES),
                    )

    def test_compiled_exclusions_legacy_windows(self) -> None:
        with patch("translation_finder.finder.version_info", (3, 11)):
            match = _compile_excludes(windows=True)
        for name in (
            ".GIT",
            ".g\N{LATIN SMALL LETTER DOTLESS I}t",
            ".g\N{LATIN CAPITAL LETTER I WITH DOT ABOVE}t",
            ".dep\N{LATIN SMALL LETTER LONG S}",
            "bu\N{LATIN SMALL LETTER DOTLESS I}ld",
            "MODULE.EGG-INFO",
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    bool(match(name)),
                    any(fnmatch(name.lower(), exclude.lower()) for exclude in EXCLUDES),
                )

    def test_excluded_files_and_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            # An excluded ancestor does not exclude the repository itself.
            root = pathlib.Path(tmpdir) / "build"
            (root / "nested").mkdir(parents=True)
            for directory in (".git", "package.egg-info", ".ruff_cache"):
                (root / directory).mkdir()
                (root / directory / "ignored.po").touch()
            for filename in (
                "draft.swp",
                ".DS_Store",
                ".hidden.po",
                "nested/catalog.po",
            ):
                (root / filename).touch()
            finder = Finder(root)

        self.assertEqual(finder.filenames, {".hidden.po", "nested/catalog.po"})
        self.assertEqual(finder.dirnames, {"nested"})
        self.assertFalse(finder.limit_reasons)

    @skipUnless(
        os.name == "posix", "Requires literal asterisks in filenames"
    )  # pragma: no cover
    def test_exclude_literal_asterisks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir) / "repo*"
            (root / "nested" / "app*").mkdir(parents=True)
            (root / "nested" / "app*" / "cs.po").touch()
            (root / "nested" / "app*.po").touch()
            (root / "nested" / "cs.po").touch()
            finder = Finder(root, max_entries=4)

        self.assertEqual(finder.filenames, {"nested/cs.po"})
        self.assertEqual(finder.dirnames, {"nested"})
        self.assertFalse(finder.limit_reasons)

    def test_mock_literal_asterisks_count_toward_entry_limit(self) -> None:
        directory = pathlib.PurePath("app*")
        files = [pathlib.PurePath(name) for name in ("app*/cs.po", "cs.po")]
        mock: PathMockType = (
            [(path, path, path.as_posix()) for path in files],
            [(directory, directory, directory.as_posix())],
        )
        finder = Finder(pathlib.PurePath(), mock=mock, max_entries=2)
        self.assertFalse(finder.dirnames)
        self.assertFalse(finder.filenames)
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.ENTRIES})

    def test_scan_with_relative_root(self) -> None:
        with tempfile.TemporaryDirectory(dir=pathlib.Path.cwd()) as tmpdir:
            root = pathlib.Path(tmpdir).relative_to(pathlib.Path.cwd())
            (root / "locale").mkdir()
            (root / "locale" / "messages.po").write_text("catalog", encoding="utf-8")
            for finder_root in (root, pathlib.PurePath(root), str(root)):
                with self.subTest(root_type=type(finder_root)):
                    finder = Finder(finder_root)
                    self.assertEqual(finder.filenames, {"locale/messages.po"})
                    self.assertEqual(finder.dirnames, {"locale"})
                    self.assertEqual(
                        list(finder.mask_matches("locale/messages.po")),
                        [pathlib.Path("locale/messages.po")],
                    )
                    with finder.open(pathlib.PurePath("locale/messages.po")) as handle:
                        self.assertEqual(handle.read(), "catalog")
                    self.assertFalse(finder.limit_reasons)

    def test_entry_limit_counts_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            target = root / "target.po"
            target.touch()
            for index in range(3):
                (root / f"link{index}").symlink_to(target)
            finder = Finder(root, max_entries=2)
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.ENTRIES})

    def test_directory_and_depth_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            (root / "a" / "b").mkdir(parents=True)
            (root / "c").mkdir()
            (root / "a" / "b" / "messages.po").touch()

            dirs = Finder(root, max_dirs=1)
            self.assertEqual(len(dirs.dirnames), 1)
            self.assertEqual(dirs.limit_reasons, {DiscoveryLimit.DIRS})

            depth = Finder(root, max_depth=1)
            self.assertFalse(depth.has_file("a/b/messages.po"))
            self.assertEqual(depth.limit_reasons, {DiscoveryLimit.DEPTH})

            complete = Finder(root, max_depth=2)
            self.assertTrue(complete.has_file("a/b/messages.po"))
            self.assertFalse(complete.limit_reasons)

    def test_mock_limits_bound_component_index(self) -> None:
        paths = [pathlib.PurePath("/".join([f"d{i}" for i in range(70)]), "x.po")]
        files = [(path, path, path.as_posix()) for path in paths]
        finder = Finder(pathlib.PurePath(), mock=(files, []))
        self.assertFalse(finder._files)
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.DEPTH})
        unlimited = Finder(pathlib.PurePath(), mock=(files, []), max_depth=None)
        self.assertEqual(list(unlimited.mask_matches("*.po")), paths)
        self.assertEqual(len(unlimited._component_ranges), 70)

    def test_shared_component_ranges(self) -> None:
        finder = self.get_finder(
            [
                "a/shared/shared/en.po",
                "a/shared/shared/fr.po",
                "b/other/en.po",
                "c/shared/en.po",
                "c/shared/fr.po",
            ]
        )
        budget = MatchBudget(4)
        self.assertEqual(
            list(finder.mask_matches("*/shared/*", budget=budget)),
            [
                pathlib.PurePath(name)
                for name in sorted(finder.filenames)
                if "shared" in name
            ],
        )
        self.assertEqual(finder._component_ranges["shared"], [range(2), range(3, 5)])
        self.assertFalse(budget.truncated)

    def test_wildcard_indexes_are_built_on_first_wildcard(self) -> None:
        finder = self.get_finder(["locale/en.po", "locale/fr.po"])
        with patch.object(
            finder, "_index_wildcard_paths", wraps=finder._index_wildcard_paths
        ) as build:
            self.assertEqual(
                list(finder.mask_matches("locale/en.po")),
                [pathlib.PurePath("locale/en.po")],
            )
            build.assert_not_called()
            self.assertEqual(len(list(finder.mask_matches("locale/*.po"))), 2)
            self.assertEqual(len(list(finder.mask_matches("*/fr.po"))), 1)
            build.assert_called_once_with()

    def test_mock_count_limits(self) -> None:
        path = pathlib.PurePath("a")
        item = (path, path, path.as_posix())
        cases: tuple[tuple[PathMockType, dict[str, int], DiscoveryLimit], ...] = (
            (([], [item]), {"max_entries": 0}, DiscoveryLimit.ENTRIES),
            (([], [item, item]), {"max_dirs": 1}, DiscoveryLimit.DIRS),
            (
                ([], [(path / "b", path / "b", "a/b")]),
                {"max_depth": 1},
                DiscoveryLimit.DEPTH,
            ),
            (([item], []), {"max_entries": 0}, DiscoveryLimit.ENTRIES),
            (([item, item], []), {"max_files": 1}, DiscoveryLimit.FILES),
            (([], [item]), {"max_path_length": 0}, DiscoveryLimit.PATH_LENGTH),
            (([item], []), {"max_path_length": 0}, DiscoveryLimit.PATH_LENGTH),
            (([], [item]), {"max_path_bytes": 0}, DiscoveryLimit.PATH_BYTES),
            (([item], []), {"max_path_bytes": 0}, DiscoveryLimit.PATH_BYTES),
        )
        for mock, limits, reason in cases:
            with self.subTest(limits=limits):
                finder = Finder(pathlib.PurePath(), mock=mock, **limits)
                self.assertEqual(finder.limit_reasons, {reason})

    def test_negative_finder_limits(self) -> None:
        for name in (
            "max_files",
            "max_dirs",
            "max_depth",
            "max_entries",
            "max_path_length",
            "max_path_bytes",
            "max_match_checks",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                Finder(pathlib.PurePath(), mock=([], []), **{name: -1})

    def test_path_length_limit(self) -> None:
        accepted_path = pathlib.PurePath("a" * 4096)
        rejected_path = pathlib.PurePath("a" * 4097)
        finder = Finder(
            pathlib.PurePath(),
            mock=(
                [
                    (accepted_path, accepted_path, accepted_path.as_posix()),
                    (rejected_path, rejected_path, rejected_path.as_posix()),
                ],
                [],
            ),
        )
        self.assertTrue(finder.has_file(accepted_path.as_posix()))
        self.assertFalse(finder.has_file(rejected_path.as_posix()))
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.PATH_LENGTH})

        unlimited = Finder(
            pathlib.PurePath(),
            mock=(
                [(rejected_path, rejected_path, rejected_path.as_posix())],
                [],
            ),
            max_path_length=None,
        )
        self.assertTrue(unlimited.has_file(rejected_path.as_posix()))

    def test_path_length_limit_during_walk(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            (root / "long").mkdir()
            (root / "wide.po").touch()
            finder = Finder(root, max_path_length=3)

        self.assertFalse(finder._files)
        self.assertFalse(finder.dirnames)
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.PATH_LENGTH})

    def test_path_bytes_mock(self) -> None:
        directory = pathlib.PurePath("é")
        paths = [directory / name for name in ("a.po", "b.po")]
        files = [(path, path, path.as_posix()) for path in paths]
        dirs = [(directory, directory, directory.as_posix())]
        # Two bytes for the directory plus seven for each file path.
        exact = Finder(pathlib.PurePath(), mock=(files, dirs), max_path_bytes=16)
        self.assertEqual(len(exact._files), 2)
        self.assertFalse(exact.limit_reasons)
        limited = Finder(pathlib.PurePath(), mock=(files, dirs), max_path_bytes=15)
        self.assertEqual(limited._files, [(paths[0].as_posix(), paths[0])])
        self.assertEqual(limited.dirnames, {"é"})
        self.assertNotIn(paths[1].as_posix(), limited._absolutes)
        self.assertEqual(limited.limit_reasons, {DiscoveryLimit.PATH_BYTES})
        unlimited = Finder(pathlib.PurePath(), mock=(files, dirs), max_path_bytes=None)
        self.assertEqual(unlimited._files, exact._files)
        self.assertFalse(unlimited.limit_reasons)

    def test_path_bytes_surrogate(self) -> None:
        path = pathlib.PurePath("\udcff.po")
        mock: PathMockType = ([(path, path, path.as_posix())], [])
        exact = Finder(pathlib.PurePath(), mock=mock, max_path_bytes=6)
        self.assertTrue(exact.has_file(path.as_posix()))
        self.assertFalse(exact.limit_reasons)
        limited = Finder(pathlib.PurePath(), mock=mock, max_path_bytes=5)
        self.assertFalse(limited._files)
        self.assertEqual(limited.limit_reasons, {DiscoveryLimit.PATH_BYTES})

    def test_path_bytes_during_walk(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            (root / "a").mkdir()
            (root / "a" / "x.po").touch()
            # One byte for the directory, six for its file.
            exact = Finder(root, max_path_bytes=7)
            self.assertTrue(exact.has_file("a/x.po"))
            self.assertFalse(exact.limit_reasons)
            limited = Finder(root, max_path_bytes=6)
            self.assertEqual(limited.dirnames, {"a"})
            self.assertFalse(limited._files)
            self.assertEqual(limited.limit_reasons, {DiscoveryLimit.PATH_BYTES})
            no_dirs = Finder(root, max_path_bytes=0)
            self.assertFalse(no_dirs.dirnames)
            self.assertFalse(no_dirs._files)
            self.assertEqual(no_dirs.limit_reasons, {DiscoveryLimit.PATH_BYTES})

    def test_path_bytes_counts_only_retained_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            (root / "excluded.swp").touch()
            (root / "long").mkdir()
            (root / "a").touch()
            finder = Finder(root, max_path_length=1, max_path_bytes=1)
        self.assertTrue(finder.has_file("a"))
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.PATH_LENGTH})

    def test_default_match_budget_reports_truncation(self) -> None:
        paths = ["a.po", "b.po", "c.po"]
        files = [
            (pathlib.PurePath(path), pathlib.PurePath(path), path) for path in paths
        ]
        finder = Finder(pathlib.PurePath(), mock=(files, []), max_match_checks=2)
        self.assertEqual(len(list(finder.mask_matches("*.po"))), 2)
        self.assertEqual(finder.limit_reasons, {DiscoveryLimit.MATCH_CHECKS})
        self.assertNotIn("*.po", finder._mask_matches_cache)

    def test_unreadable_root_is_reported(self) -> None:
        root = pathlib.Path("root")
        with (
            patch("translation_finder.finder.scandir", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            Finder(root)

    def test_open_mock_file_rejects_non_real_path(self) -> None:
        finder = Finder(
            pathlib.PurePath(),
            mock=(
                [
                    (
                        pathlib.PurePath("mock.txt"),
                        pathlib.PurePath("mock.txt"),
                        "mock.txt",
                    ),
                ],
                [],
            ),
        )
        with self.assertRaisesRegex(TypeError, "Not a real file"):
            finder.open(pathlib.PurePath("mock.txt"))

    def test_generated_directories_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            for dirname in (
                "build",
                "dist",
                "node_modules",
                "package.egg-info",
                ".ruff_cache",
                ".mypy_cache",
            ):
                directory = root / dirname
                directory.mkdir()
                (directory / "messages.po").write_text("", encoding="utf-8")

            finder = Finder(root)

        self.assertEqual(finder._files, [])
        self.assertEqual(finder.dirnames, set())


class FinderOpenTest(TestCase):
    def test_process_path(self) -> None:
        root = pathlib.Path(__file__).parent
        finder = Finder(root, mock=([], []))
        absolute = root / "test_finder.py"

        self.assertEqual(
            finder.process_path(absolute),
            (absolute, pathlib.Path("test_finder.py"), "test_finder.py"),
        )

    def test_open_regular_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            (root / "en.json").write_bytes(b'{"hello": "world"}')
            finder = Finder(root)
            for nofollow in (getattr(os, "O_NOFOLLOW", 0), 0):
                with (
                    self.subTest(nofollow=nofollow),
                    patch.object(os, "O_NOFOLLOW", nofollow, create=True),
                ):
                    with finder.open(pathlib.Path("en.json")) as handle:
                        self.assertEqual(handle.read(), '{"hello": "world"}')
                    with finder.open(pathlib.Path("en.json"), "rb") as handle:
                        self.assertEqual(handle.read(), b'{"hello": "world"}')

    def test_open_fstat_failure_closes_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            (root / "en.json").touch()
            finder = Finder(root)
            with (
                patch.object(os, "fstat", side_effect=OSError("stat failed")),
                patch.object(os, "close", wraps=os.close) as close,
                self.assertRaisesRegex(OSError, "stat failed"),
            ):
                finder.open(pathlib.Path("en.json"))
            close.assert_called_once()
            with self.assertRaises(OSError):
                os.fstat(close.call_args.args[0])

    def test_open_replaced_directory_without_nofollow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            path = root / "en.json"
            path.touch()
            finder = Finder(root)
            path.unlink()
            path.mkdir()
            with (
                patch.object(os, "O_NOFOLLOW", 0, create=True),
                self.assertRaisesRegex(OSError, "Not a regular file"),
            ):
                finder.open(pathlib.Path("en.json"))

    # Coverage includes tests; platform-specific bodies cannot run on Windows.
    @skipUnless(sys.platform != "win32", "Requires symlink support")  # pragma: no cover
    def test_open_replaced_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            path = root / "en.json"
            path.touch()
            (root / "target.json").write_text("{}")
            finder = Finder(root)
            path.unlink()
            path.symlink_to(root / "target.json")
            for nofollow in (getattr(os, "O_NOFOLLOW", 0), 0):
                with (
                    self.subTest(nofollow=nofollow),
                    patch.object(os, "O_NOFOLLOW", nofollow, create=True),
                    self.assertRaises(OSError),
                ):
                    finder.open(pathlib.Path("en.json"))

    @skipUnless(hasattr(os, "mkfifo"), "Requires FIFOs")  # pragma: no cover
    def test_fifo_discovery_and_replacement_do_not_block(self) -> None:
        # Keep potentially blocking operations in a child that can be killed.
        script = """
import ntpath
import os
import posixpath
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from translation_finder import discover
from translation_finder.finder import Finder

check = TestCase()
root = Path(sys.argv[1])
path = root / "en.json"
os.mkfifo(path)
finder = Finder(root)
check.assertFalse(finder.has_file("en.json"))
check.assertEqual(list(finder.mask_matches("*.json")), [])
check.assertEqual(list(finder.filter_masks("*.json")), [])
check.assertEqual(discover(root), [])
check.assertEqual(discover(root, eager=True), [])
path.unlink()
path.write_text('{}')
check.assertTrue(discover(root))
finder = Finder(root)
path.unlink()
os.mkfifo(path)
with patch.object(os, "close", wraps=os.close) as close:
    with check.assertRaises(OSError):
        finder.open(Path("en.json"), "rb")
    close.assert_called_once()
    with check.assertRaises(OSError):
        os.fstat(close.call_args.args[0])
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
                [sys.executable, "-c", script, tmpdir],
                check=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.stdout, b"")

    @skipUnless(sys.platform != "win32", "Requires Unix sockets")  # pragma: no cover
    def test_socket_is_not_indexed(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            socket.socket(socket.AF_UNIX) as server,
        ):
            root = pathlib.Path(tmpdir)
            server.bind(str(root / "en.json"))
            (root / "cs.json").write_text("{}")
            finder = Finder(root)
            self.assertEqual(finder.filenames, {"cs.json"})
            self.assertEqual(
                list(finder.filter_masks("*.json")), [pathlib.Path("cs.json")]
            )

    def test_open_nonregular_descriptor_is_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            (root / "en.json").touch()
            finder = Finder(root)
            with (
                patch.object(os, "fstat", return_value=os.stat_result((0,) * 10)),
                patch.object(os, "close", wraps=os.close) as close,
                self.assertRaisesRegex(OSError, "Not a regular file"),
            ):
                finder.open(pathlib.Path("en.json"))
            close.assert_called_once()
            with self.assertRaises(OSError):
                os.fstat(close.call_args.args[0])
