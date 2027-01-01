# Copyright © Michal Čihař <michal@weblate.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later
# ruff:file-ignore[private-member-access]
"""Translation discovery tests."""

from __future__ import annotations

import csv
import json
import sys
import tempfile
from configparser import RawConfigParser
from io import BytesIO
from itertools import product
from operator import itemgetter
from pathlib import Path, PurePath, PurePosixPath
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_IFDIR
from time import monotonic
from types import SimpleNamespace
from typing import TYPE_CHECKING, SupportsIndex, cast
from unittest import TestCase, skipUnless
from unittest.mock import patch

from . import api as api_module
from .discovery import base as base_module
from .discovery import files as files_module
from .discovery import transifex as transifex_module
from .discovery.base import BaseDiscovery, DiscoveryResult
from .discovery.files import (
    AndroidDiscovery,
    AppStoreDiscovery,
    ARBDiscovery,
    AsciiDocDiscovery,
    CatkeysDiscovery,
    CMPDiscovery,
    CSVDiscovery,
    DokuWikiDiscovery,
    DTDDiscovery,
    FlatXMLDiscovery,
    FluentDiscovery,
    FormatJSDiscovery,
    GettextDiscovery,
    HTMLDiscovery,
    IDMLDiscovery,
    JavaDiscovery,
    JoomlaDiscovery,
    JSONDiscovery,
    MDXDiscovery,
    MediaWikiDiscovery,
    Mi18nDiscovery,
    MOKODiscovery,
    OSXDiscovery,
    PHPDiscovery,
    QtDiscovery,
    RCDiscovery,
    ResourceDictionaryDiscovery,
    RESXDiscovery,
    StringsdictDiscovery,
    TOMLDiscovery,
    TXTDiscovery,
    WebExtensionDiscovery,
    WXLDiscovery,
    XliffDiscovery,
    XLSXDiscovery,
    YAMLDiscovery,
)
from .discovery.result import DiscoveryCandidate, DiscoveryLimit
from .discovery.transifex import TransifexDiscovery
from .finder import Finder, _StarMatcher

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from translation_finder._paths import DiscoveryPath

    from .discovery.base import ResultDict

TEST_DATA = Path(__file__).parent / "test_data"


class DiscoveryTestCase(TestCase):
    maxDiff = None

    @staticmethod
    def get_finder(paths: list[str], dirs: list[str] | None = None) -> Finder:
        if dirs is None:
            dirs = []
        return Finder(
            PurePath(),
            mock=(
                [(PurePath(path), PurePath(path), path) for path in paths],
                [(PurePath(path), PurePath(path), path) for path in dirs],
            ),
        )

    @staticmethod
    def get_real_finder() -> Finder:
        return Finder(TEST_DATA)

    @staticmethod
    def get_candidate(
        discovery: BaseDiscovery, result: ResultDict
    ) -> DiscoveryCandidate:
        """Build a candidate for direct content-detection tests."""
        mask = result.get("filemask", result.get("template", ""))
        paths = list(discovery.finder.mask_matches(mask)) if mask else []
        return DiscoveryCandidate(result, paths)

    def assert_discovery(
        self, actual: Iterable[DiscoveryResult], expected: list[ResultDict]
    ) -> None:
        actual_list = sorted(actual, key=itemgetter("filemask"))
        expected_list = sorted(expected, key=itemgetter("filemask"))
        self.assertEqual(
            len(actual_list), len(expected_list), "Mismatched count of results"
        )
        for i, value in enumerate(actual_list):
            self.assertIsInstance(value, DiscoveryResult)
            self.assertEqual(value.data, expected_list[i])


class DiscoveryBaseTest(DiscoveryTestCase):
    def test_wildcard_replacement_treats_backslashes_literally(self) -> None:
        checks = (
            (r"locales/x\g<99>-en.po", r"locales/x\g<99>-*.po"),
            (r"locales/x\X-en.po", r"locales/x\X-*.po"),
        )
        for path, expected in checks:
            with self.subTest(path=path):
                pure_path = PurePosixPath(path)
                finder = Finder(
                    PurePosixPath(), mock=([(pure_path, pure_path, path)], [])
                )
                discovery = BaseDiscovery(finder)

                candidates = list(discovery.get_masks())
                self.assertEqual(
                    [item.result for item in candidates], [{"filemask": expected}]
                )
                self.assertEqual(candidates[0].paths, [pure_path])

    def test_explicit_source_language_template(self) -> None:
        discovery = JSONDiscovery(self.get_finder(["locale/cs.json"]))
        result: ResultDict = {"filemask": "locale/*.json"}
        discovery.fill_in_template(result, "cs")
        self.assertEqual(result["template"], "locale/cs.json")

    def test_hint_without_matching_mask(self) -> None:
        discovery = JSONDiscovery(self.get_finder([]))
        self.assertEqual(list(discovery.get_masks(hint="messages.po")), [])

    def test_eager_discovery_without_template(self) -> None:
        discovery = JSONDiscovery(self.get_finder(["locale/cs.json"]))
        self.assert_discovery(
            discovery.discover(eager=True),
            [{"filemask": "locale/*.json", "file_format": "json-nested"}],
        )

    def test_eager_discovery_skips_suffixless_paths(self) -> None:
        class DirectoryDiscovery(BaseDiscovery):
            file_format = "txt"

            def filter_files(self) -> Generator[PurePath]:  # ruff:ignore[unused-self]
                yield PurePath("locale/en-US")

        discovery = DirectoryDiscovery(self.get_finder([]))
        self.assert_discovery(discovery.discover(eager=True), [])

    def test_encoding_discovery_without_template_or_new_params(self) -> None:
        class DetectionResult:
            encoding = "utf_8"

        class Detection:
            @staticmethod
            def best() -> DetectionResult:
                return DetectionResult()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "messages_cs.properties").write_text("hello=world\n")
            finder = Finder(tmppath)
            discovery = JavaDiscovery(finder)
            result: ResultDict = {
                "filemask": "messages_*.properties",
                "file_format_params": {"existing": True},
            }

            with patch.object(base_module, "from_bytes", return_value=Detection()):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(
            result["file_format_params"],
            {"existing": True, "properties_encoding": "utf-8"},
        )

    def test_encoding_parameter_without_format_mapping(self) -> None:
        discovery = OSXDiscovery(self.get_finder([]))
        for file_format in (None, "strings", "json"):
            with self.subTest(file_format=file_format):
                result: ResultDict = {"filemask": "*"}
                if file_format is not None:
                    result["file_format"] = file_format
                self.assertEqual(
                    discovery.get_encoding_parameter(result),
                    "" if file_format == "json" else "strings_encoding",
                )

    def test_set_encoding_parameter_for_unsupported_format(self) -> None:
        discovery = OSXDiscovery(self.get_finder([]))
        result: ResultDict = {
            "filemask": "*.json",
            "file_format": "json",
            "file_format_params": {"strings_encoding": "utf-8", "existing": True},
        }

        discovery.set_encoding_parameter(result, "utf-16")

        self.assertEqual(
            result,
            {
                "filemask": "*.json",
                "file_format": "json",
                "file_format_params": {"existing": True},
            },
        )

    def test_encoding_discovery_without_detection_result(self) -> None:
        class Detection:
            @staticmethod
            def best() -> None:
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "messages_cs.properties").write_text("hello=world\n")
            finder = Finder(tmppath)
            discovery = JavaDiscovery(finder)
            result: ResultDict = {"filemask": "messages_*.properties"}

            with patch.object(base_module, "from_bytes", return_value=Detection()):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertNotIn("file_format_params", result)

    def test_non_english_variant_aliases(self) -> None:
        discovery = AppStoreDiscovery(self.get_finder([]))
        self.assertEqual(discovery.get_language_aliases("cs"), ["cs"])

    def test_encoding_discovery_skips_unreadable_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            missing = root / "a.properties"
            missing.touch()
            (root / "b.properties").write_bytes(
                b"\xff\xfe" + "hello=world".encode("utf-16-le")
            )
            finder = Finder(root)
            missing.unlink()
            discovery = JavaDiscovery(finder)
            result: ResultDict = {"filemask": "*.properties"}
            self.assertEqual(
                discovery.detect_encoding(self.get_candidate(discovery, result)),
                "utf-16",
            )

    def test_encoding_discovery_reads_bounded_sample(self) -> None:
        class DetectionResult:
            encoding = "utf_8"

        class Detection:
            @staticmethod
            def best() -> DetectionResult:
                return DetectionResult()

        class TrackingBytesIO(BytesIO):
            def __init__(self, content: bytes) -> None:
                super().__init__(content)
                self.read_sizes: list[int | None] = []

            def read(self, size: int | None = -1) -> bytes:
                self.read_sizes.append(size)
                return super().read(size)

        class SampleFinder:
            @staticmethod
            def mask_matches(
                _mask: str, *, budget: object | None = None
            ) -> Generator[Path]:
                del budget
                yield Path("sample.properties")

            @staticmethod
            def open(_path: Path, _mode: str) -> TrackingBytesIO:
                return handle

        handle = TrackingBytesIO(b"abc\xe2\x82\xacrest")
        discovery = JavaDiscovery(cast("Finder", SampleFinder()))
        result: ResultDict = {"filemask": "*.properties"}
        with (
            patch.object(base_module, "FORMAT_SNIFF_MAX_BYTES", 4),
            patch.object(base_module, "from_bytes", return_value=Detection()) as detect,
        ):
            self.assertEqual(
                discovery.detect_encoding(self.get_candidate(discovery, result)),
                "utf-8",
            )

        self.assertEqual(handle.read_sizes, [5])
        detect.assert_called_once_with(
            b"abc", cp_isolation=["ascii", "utf_8", "utf_16"]
        )

    def test_encoding_discovery_preserves_complete_sample(self) -> None:
        class Detection:
            @staticmethod
            def best() -> None:
                return None

        content = b"abc\xe2"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "sample.properties").write_bytes(content)
            discovery = JavaDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "*.properties"}
            with (
                patch.object(base_module, "FORMAT_SNIFF_MAX_BYTES", 4),
                patch.object(
                    base_module, "from_bytes", return_value=Detection()
                ) as detect,
            ):
                self.assertIsNone(
                    discovery.detect_encoding(self.get_candidate(discovery, result))
                )

        detect.assert_called_once_with(
            content, cp_isolation=["ascii", "utf_8", "utf_16"]
        )

    def test_encoding_discovery_uses_non_ascii_translation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "messages_en.properties").write_text("hello=world\n")
            (tmppath / "messages_fr.properties").write_text(
                "hello=monde étoilé\n", encoding="utf-8"
            )
            discovery = JavaDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "messages_*.properties"}

            self.assertEqual(
                discovery.detect_encoding(self.get_candidate(discovery, result)),
                "utf-8",
            )

    def test_encoding_discovery_keeps_ascii_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "messages_en.properties").write_text("hello=world\n")
            (tmppath / "messages_fr.properties").write_text("hello=monde\n")
            discovery = JavaDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "messages_*.properties"}

            self.assertIsNone(
                discovery.detect_encoding(self.get_candidate(discovery, result))
            )

    def test_encoding_discovery_limits_charset_candidates(self) -> None:
        class Detection:
            @staticmethod
            def best() -> None:
                return None

        content = b"\x80" * 16
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "messages_en.properties").write_bytes(content)
            (tmppath / "messages_fr.properties").write_bytes(content)
            discovery = JavaDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "messages_*.properties"}

            with patch.object(
                base_module, "from_bytes", return_value=Detection()
            ) as detect:
                self.assertIsNone(
                    discovery.detect_encoding(self.get_candidate(discovery, result))
                )

        self.assertEqual(detect.call_count, 2)
        for detector_call in detect.call_args_list:
            self.assertEqual(detector_call.args, (content,))
            self.assertEqual(
                detector_call.kwargs,
                {"cp_isolation": ["ascii", "utf_8", "utf_16"]},
            )

    def test_trim_incomplete_utf8_tail(self) -> None:
        complete = "Příliš žluťoučký".encode()
        character = "€".encode()
        for length in range(1, len(character)):
            with self.subTest(length=length):
                self.assertEqual(
                    base_module._trim_incomplete_unicode_tail(
                        complete + character[:length]
                    ),
                    complete,
                )

    def test_trim_incomplete_utf16_tail(self) -> None:
        for byte_order, bom in (
            ("utf-16-le", b"\xff\xfe"),
            ("utf-16-be", b"\xfe\xff"),
        ):
            complete = bom + "Complete".encode(byte_order)
            character = "😀".encode(byte_order)
            for length in range(1, len(character)):
                with self.subTest(byte_order=byte_order, length=length):
                    self.assertEqual(
                        base_module._trim_incomplete_unicode_tail(
                            complete + character[:length]
                        ),
                        complete,
                    )

    def test_trim_incomplete_utf32_tail(self) -> None:
        for byte_order, bom in (
            ("utf-32-le", b"\xff\xfe\x00\x00"),
            ("utf-32-be", b"\x00\x00\xfe\xff"),
        ):
            complete = bom + "Complete".encode(byte_order)
            character = "€".encode(byte_order)
            for length in range(1, len(character)):
                with self.subTest(byte_order=byte_order, length=length):
                    self.assertEqual(
                        base_module._trim_incomplete_unicode_tail(
                            complete + character[:length]
                        ),
                        complete,
                    )

    def test_trim_incomplete_unicode_tail_preserves_interior_errors(self) -> None:
        content = b"valid\xffinvalid\xe2"
        self.assertEqual(base_module._trim_incomplete_unicode_tail(content), content)


class DiscoveryPathIndexTest(DiscoveryTestCase):
    def test_exhausted_discovery_budget_rejects_candidate(self) -> None:
        budget = base_module.DiscoveryBudget(0)

        self.assertFalse(budget.consume_candidate())
        self.assertTrue(budget.truncated)

    def test_script_and_region(self) -> None:
        discovery = GettextDiscovery(self.get_finder(["ff-Latn-SN/messages.po"]))
        self.assertEqual(
            list(discovery.discover()),
            [{"filemask": "*/messages.po", "file_format": "po"}],
        )
        self.assertEqual(
            discovery.get_wildcard("messages_uz_Cyrl_UZ.po"), "messages_*.po"
        )
        for code in (
            "ff-SN-Latn",
            "ff-Latn-Cyrl",
            "ff-Latn-invalid",
            "ff-Latn-SN-extra",
        ):
            with self.subTest(code=code):
                self.assertFalse(BaseDiscovery.is_language_code(code))

    def test_script_with_numeric_region(self) -> None:
        discovery = GettextDiscovery(self.get_finder([]))
        self.assertEqual(
            discovery.get_wildcard("messages_es_Latn_419.po"), "messages_*.po"
        )
        self.assertTrue(BaseDiscovery.is_language_code("en-Latn-150"))
        self.assertFalse(BaseDiscovery.is_language_code("ff-Latn-419"))
        self.assertFalse(BaseDiscovery.is_language_code("de-Latn-1901"))

    def test_language_masks_per_path_are_bounded(self) -> None:
        codes = sorted(
            code
            for code in base_module.LANGUAGES
            if BaseDiscovery.is_language_code(code)
        )[: base_module.MAX_MASKS_PER_PATH + 1]
        path = PurePath(*codes, "messages.po")
        discovery = GettextDiscovery(
            Finder(PurePath(), mock=([(path, path, path.as_posix())], []))
        )

        with self.assertWarnsRegex(RuntimeWarning, "results may be incomplete"):
            results = list(discovery.discover())

        self.assertEqual(len(results), base_module.MAX_MASKS_PER_PATH)
        with self.assertWarnsRegex(RuntimeWarning, "results may be incomplete"):
            candidates = list(discovery.get_masks())
        self.assertEqual(len(candidates), base_module.MAX_MASKS_PER_PATH)

        files = [(path, path, path.as_posix())]
        api_results = api_module.discover(PurePath(), mock=(files, []))
        self.assertIn(DiscoveryLimit.MASKS_PER_PATH, api_results.limit_reasons)

    def test_duplicate_candidates_consume_discovery_budget(self) -> None:
        generated = 0

        class DuplicateDiscovery(BaseDiscovery):
            file_format = "json"

            def get_masks(  # ruff: ignore[unused-self]
                self, *, eager: bool = False, hint: str | None = None
            ) -> Generator[DiscoveryCandidate]:
                nonlocal generated
                del eager, hint
                for _index in range(base_module.DISCOVERY_MAX_CANDIDATES + 1):
                    generated += 1
                    yield DiscoveryCandidate(
                        {"filemask": "locale/*.json"},
                        [PurePath("locale/cs.json")],
                    )

        discovery = DuplicateDiscovery(self.get_finder(["locale/cs.json"]))

        with self.assertWarnsRegex(RuntimeWarning, "results may be incomplete"):
            results = list(discovery.discover())

        self.assertEqual(len(results), 1)
        self.assertEqual(generated, base_module.DISCOVERY_MAX_CANDIDATES + 1)

    def test_new_base_fallback_is_cached_by_directory(self) -> None:
        discovery = GettextDiscovery(self.get_finder([]))
        discovery._new_base_by_directory = {
            "locale": (0, PurePath("locale/messages.pot"))
        }
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {}
        first: ResultDict = {"filemask": "locale/deep/*/first.po"}
        second: ResultDict = {"filemask": "locale/deep/*/second.po"}

        discovery.fill_in_new_base(first)
        self.assertEqual(
            discovery._new_base_fallback_cache,
            {"locale/deep/*": "locale/messages.pot"},
        )
        discovery.fill_in_new_base(second)

        self.assertEqual(first["new_base"], "locale/messages.pot")
        self.assertEqual(second["new_base"], "locale/messages.pot")

    def test_cached_new_base_without_exact_match_skips_ancestor_walk(self) -> None:
        class CountingPath(str):  # ruff: ignore[subclass-builtin]
            __slots__ = ()
            rsplit_count = 0

            def rsplit(
                self, sep: str | None = None, maxsplit: SupportsIndex = -1
            ) -> list[str]:
                type(self).rsplit_count += 1
                return super().rsplit(sep, maxsplit)

        discovery = GettextDiscovery(self.get_finder([]))
        discovery._new_base_by_directory = {
            "locale": (0, PurePath("locale/messages.pot"))
        }
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {}
        discovery._new_base_fallback_cache = {"locale/deep/*": "locale/messages.pot"}
        path = CountingPath("locale/deep/*/second.po")
        result: ResultDict = {"filemask": path}

        discovery.fill_in_new_base(result)

        self.assertEqual(result["new_base"], "locale/messages.pot")
        self.assertEqual(path.rsplit_count, 2)

    def test_new_base_empty_index_skips_ancestor_walk(self) -> None:
        discovery = GettextDiscovery(self.get_finder([]))
        discovery._new_base_by_directory = {}
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {}
        result: ResultDict = {"filemask": "deeply/nested/*/messages.po"}

        discovery.fill_in_new_base(result)

        self.assertNotIn("new_base", result)

    def test_new_base_exact_checks_do_not_repeat_ancestor_walks(self) -> None:
        count = 100
        directory = "/".join(["locale", *(["deep"] * 100), "*"])
        discovery = GettextDiscovery(self.get_finder([]))
        fallback = (0, PurePath("locale/messages.pot"))
        discovery._new_base_by_directory = {"locale": fallback}
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {
            f"file{index}.pot": [
                ("unrelated", (index + 1, PurePath(f"unrelated/file{index}.pot")))
            ]
            for index in range(count)
        }
        budget = base_module.DiscoveryBudget(new_base_checks=10_000)
        discovery._set_run_discovery_budget(budget)

        results: list[ResultDict] = [
            {"filemask": f"{directory}/file{index}.po"} for index in range(count)
        ]
        for result in results:
            discovery.fill_in_new_base(result)

        self.assertTrue(
            all(result.get("new_base") == "locale/messages.pot" for result in results)
        )
        assert budget.remaining_new_base_checks is not None  # ruff: ignore[assert]
        self.assertEqual(
            10_000 - budget.remaining_new_base_checks,
            count + directory.count("/") + 1,
        )

    def test_new_base_check_budget_does_not_cache_partial_lookup(self) -> None:
        discovery = GettextDiscovery(self.get_finder([]))
        fallback = (0, PurePath("locale/messages.pot"))
        discovery._new_base_by_directory = {"locale": fallback}
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {
            "file.pot": [
                ("first", (1, PurePath("first/file.pot"))),
                ("second", (2, PurePath("second/file.pot"))),
            ]
        }
        budget = base_module.DiscoveryBudget(new_base_checks=1)
        discovery._set_run_discovery_budget(budget)
        result: ResultDict = {"filemask": "locale/deep/*/file.po"}

        discovery.fill_in_new_base(result)

        self.assertNotIn("new_base", result)
        self.assertEqual(discovery._new_base_fallback_cache, {})
        self.assertEqual(
            budget.limit_reasons,
            {DiscoveryLimit.NEW_BASE_CHECKS},
        )

    def test_new_base_fallback_budget_does_not_cache_partial_lookup(self) -> None:
        discovery = GettextDiscovery(self.get_finder([]))
        fallback = (0, PurePath("locale/messages.pot"))
        discovery._new_base_by_directory = {"locale": fallback}
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {}
        budget = base_module.DiscoveryBudget(new_base_checks=1)
        discovery._set_run_discovery_budget(budget)
        result: ResultDict = {"filemask": "locale/deep/*/file.po"}

        discovery.fill_in_new_base(result)

        self.assertNotIn("new_base", result)
        self.assertEqual(discovery._new_base_fallback_cache, {})
        self.assertEqual(
            budget.limit_reasons,
            {DiscoveryLimit.NEW_BASE_CHECKS},
        )

    def test_new_base_fallback_found_at_budget_boundary(self) -> None:
        discovery = GettextDiscovery(self.get_finder([]))
        fallback = (0, PurePath("locale/deep/messages.pot"))
        discovery._new_base_by_directory = {"locale/deep/*": fallback}
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {}
        budget = base_module.DiscoveryBudget(new_base_checks=1)
        discovery._set_run_discovery_budget(budget)
        result: ResultDict = {"filemask": "locale/deep/*/file.po"}

        discovery.fill_in_new_base(result)

        self.assertEqual(result["new_base"], "locale/deep/messages.pot")
        self.assertEqual(
            discovery._new_base_fallback_cache,
            {"locale/deep/*": "locale/deep/messages.pot"},
        )
        self.assertEqual(budget.limit_reasons, set())

    def test_cached_new_base_does_not_consume_budget(self) -> None:
        discovery = GettextDiscovery(self.get_finder([]))
        fallback = (0, PurePath("locale/messages.pot"))
        discovery._new_base_by_directory = {"locale": fallback}
        discovery._new_base_by_name = {}
        discovery._new_bases_by_name = {}
        discovery._new_base_fallback_cache = {"locale/deep/*": "locale/messages.pot"}
        budget = base_module.DiscoveryBudget(new_base_checks=0)
        discovery._set_run_discovery_budget(budget)
        result: ResultDict = {"filemask": "locale/deep/*/file.po"}

        discovery.fill_in_new_base(result)

        self.assertEqual(result["new_base"], "locale/messages.pot")
        self.assertEqual(budget.limit_reasons, set())

    def test_duplicate_masks_merge_confirmed_paths(self) -> None:
        class RecordingDiscovery(BaseDiscovery):
            file_format = "json"

            def __init__(self, finder: Finder) -> None:
                super().__init__(finder)
                self.inspected: list[DiscoveryPath] = []

            def get_masks(  # ruff: ignore[unused-self]
                self, *, eager: bool = False, hint: str | None = None
            ) -> Generator[DiscoveryCandidate]:
                del eager, hint
                result: ResultDict = {"filemask": "locale/*.json"}
                yield DiscoveryCandidate(result, [PurePath("locale/cs.json")])
                yield DiscoveryCandidate(
                    result,
                    [PurePath("locale/cs.json"), PurePath("locale/de.json")],
                )

            def adjust_format(self, candidate: DiscoveryCandidate) -> None:
                self.inspected = list(self._result_paths(candidate))

        discovery = RecordingDiscovery(
            self.get_finder(["locale/cs.json", "locale/de.json"])
        )

        results = list(discovery.discover())

        self.assertEqual(
            discovery.inspected,
            [PurePath("locale/cs.json"), PurePath("locale/de.json")],
        )
        self.assert_discovery(
            results, [{"filemask": "locale/*.json", "file_format": "json"}]
        )

    def test_generated_path_candidate_evaluation_is_linear(self) -> None:
        count = 30
        finder = self.get_finder(
            [f"en/x{index}-en/messages.properties" for index in range(count)]
        )
        discovery = JavaDiscovery(finder)

        with patch.object(
            _StarMatcher, "matches", autospec=True, side_effect=_StarMatcher.matches
        ) as matches:
            results = list(discovery.discover())

        self.assertEqual(len(results), count)
        self.assertEqual(matches.call_count, 0)

    def test_api_candidate_evaluation_is_linear(self) -> None:
        count = 30
        paths = [f"en/x{index}-en/messages.properties" for index in range(count)]
        files = [(PurePath(path), PurePath(path), path) for path in paths]

        with patch.object(
            _StarMatcher, "matches", autospec=True, side_effect=_StarMatcher.matches
        ) as matches:
            results = api_module.discover(PurePath(), mock=(files, []))

        self.assertEqual(len(results), count)
        self.assertEqual(matches.call_count, 0)

    def test_generated_paths_avoid_wildcard_rescans(self) -> None:
        checks = (
            (JavaDiscovery, ".properties", "key=value\n", 20),
            (JSONDiscovery, ".json", "[]\n", 0),
            (QtDiscovery, ".ts", '<TS version="2.1"></TS>\n', 20),
        )
        for discovery_class, suffix, content, result_count in checks:
            with (
                self.subTest(discovery=discovery_class.__name__),
                tempfile.TemporaryDirectory() as tmpdir,
            ):
                root = Path(tmpdir)
                for index in range(20):
                    (root / f"u{index}_cs{suffix}").write_text(content)
                finder = Finder(root)
                discovery = discovery_class(finder)

                with patch.object(
                    _StarMatcher,
                    "matches",
                    autospec=True,
                    side_effect=_StarMatcher.matches,
                ) as matches:
                    results = list(discovery.discover())

                self.assertEqual(len(results), result_count)
                self.assertEqual(matches.call_count, 0)

    def test_custom_generated_paths_avoid_wildcard_rescans(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for index in range(20):
                directory = root / f"d{index}" / "en.lproj"
                directory.mkdir(parents=True)
                (directory / "messages.strings").write_text("key=value\n")
            finder = Finder(root)
            discovery = OSXDiscovery(finder)

            with patch.object(
                _StarMatcher, "matches", autospec=True, side_effect=_StarMatcher.matches
            ) as matches:
                results = list(discovery.discover())

            self.assertEqual(len(results), 20)
            self.assertEqual(matches.call_count, 0)

    def test_incidental_glob_matches_are_not_inspected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "messages_cs.json").write_text("[]\n")
            (root / "messages_custom.json").write_text('{"key": "value"}\n')
            discovery = JSONDiscovery(Finder(root))

            results = list(discovery.discover())

        self.assert_discovery(results, [])


class EncodingDiscoveryLimitTest(DiscoveryTestCase):
    def test_total_sample_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "messages_en.properties").write_bytes(b"abcd")
            (tmppath / "messages_fr.properties").write_text(
                "hello=monde étoilé\n", encoding="utf-8"
            )
            discovery = JavaDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "messages_*.properties"}

            with patch.object(base_module, "FORMAT_SNIFF_MAX_BYTES", 4):
                self.assertIsNone(
                    discovery.detect_encoding(self.get_candidate(discovery, result))
                )

    def test_sampled_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "messages_en.properties").write_text("hello=world\n")
            (tmppath / "messages_fr.properties").write_text(
                "hello=monde étoilé\n", encoding="utf-8"
            )
            discovery = JavaDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "messages_*.properties"}

            with patch.object(base_module, "ENCODING_SNIFF_MAX_FILES", 1):
                self.assertIsNone(
                    discovery.detect_encoding(self.get_candidate(discovery, result))
                )


class GettextTest(DiscoveryTestCase):
    maxDiff = None

    def test_basic(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(
                [
                    "locales/cs/messages.po",
                    "locales/de/messages.po",
                    "locales/messages.pot",
                    "locales/cs/other.po",
                    "locales/de/other.po",
                    "locales/en/other.po",
                    "locales/other.pot",
                    "locale/pl_PL/LC_MESSAGES/emote_collector.po",
                    "locale/es_ES/LC_MESSAGES/emote_collector.po",
                    "locale/hu_HU/LC_MESSAGES/emote_collector.po",
                    "help/pt_BR/pt_BR.po",
                    "help/nl/nl.po",
                    "help/de/de.po",
                    "Source/WebCore/platform/gtk/po/ar.po",
                    "Source/WebCore/platform/gtk/po/pt.po",
                    "Source/WebCore/platform/gtk/po/sv.po",
                    "desktop-docs/gpl/sr/sr.po",
                    "desktop-docs/gpl/sr@latin/sr@latin.po",
                    "po/jp/rawhide/pages/welcome/Welcome.po",
                    "pot/rawhide/pages/welcome/Welcome.pot",
                    "de/LC_MESSAGES/pot_not_honored.po",
                    "pot_not_honored.pot",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "file_format": "po",
                    "filemask": "*/LC_MESSAGES/pot_not_honored.po",
                    "new_base": "pot_not_honored.pot",
                },
                {
                    "filemask": "locales/*/messages.po",
                    "file_format": "po",
                    "new_base": "locales/messages.pot",
                },
                {
                    "filemask": "locales/*/other.po",
                    "file_format": "po",
                    "new_base": "locales/other.pot",
                },
                {
                    "filemask": "locales/*/other.po",
                    "file_format": "po-mono",
                    "new_base": "locales/other.pot",
                    "template": "locales/en/other.po",
                },
                {
                    "filemask": "locale/*/LC_MESSAGES/emote_collector.po",
                    "file_format": "po",
                },
                {"filemask": "help/*/*.po", "file_format": "po"},
                {"file_format": "po", "filemask": "desktop-docs/gpl/*/*.po"},
                {
                    "filemask": "Source/WebCore/platform/gtk/po/*.po",
                    "file_format": "po",
                },
                {
                    "file_format": "po",
                    "filemask": "po/*/rawhide/pages/welcome/Welcome.po",
                    "new_base": "pot/rawhide/pages/welcome/Welcome.pot",
                },
            ],
        )

    def test_duplicate_code(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(
                [
                    "locales/messages.pot",
                    "locales/cs/other/cs/messages.po",
                    "locales/de/other/de/messages.po",
                    "help/ar/ar.po",
                    "po/cs/docs.po",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {"filemask": "po/*/docs.po", "file_format": "po"},
                {
                    "filemask": "locales/*/other/*/messages.po",
                    "file_format": "po",
                    "new_base": "locales/messages.pot",
                },
                {"filemask": "help/*/*.po", "file_format": "po"},
            ],
        )

    def test_double(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(
                [
                    "locale/bag_de-DE.po",
                    "locale/baz-de-DE.po",
                    "locale/foo-de_DE.po",
                    "locale/foa_de_DE.po",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {"filemask": "locale/foa_*.po", "file_format": "po"},
                {"filemask": "locale/foo-*.po", "file_format": "po"},
                {"filemask": "locale/bag_*.po", "file_format": "po"},
                {"filemask": "locale/baz-*.po", "file_format": "po"},
            ],
        )

    def test_uppercase(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(
                [
                    "sources/localization/Xenko.Core.Presentation.pot",
                    "sources/localization/ja/Xenko.Core.Assets.Editor.ja.po",
                    "sources/localization/ja/Xenko.GameStudio.ja.po",
                    "sources/localization/ja/Xenko.Assets.Presentation.ja.po",
                    "sources/localization/ja/Xenko.Core.Presentation.ja.po",
                    "sources/localization/Xenko.Core.Assets.Editor.pot",
                    "sources/localization/fr/Xenko.Core.Presentation.fr.po",
                    "sources/localization/fr/Xenko.Assets.Presentation.fr.po",
                    "sources/localization/fr/Xenko.GameStudio.fr.po",
                    "sources/localization/fr/Xenko.Core.Assets.Editor.fr.po",
                    "sources/localization/Xenko.GameStudio.pot",
                    "sources/localization/Xenko.Assets.Presentation.pot",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "sources/localization/*/Xenko.Core.Assets.Editor.*.po",
                    "file_format": "po",
                    "new_base": "sources/localization/Xenko.Core.Assets.Editor.pot",
                },
                {
                    "filemask": "sources/localization/*/Xenko.Assets.Presentation.*.po",
                    "file_format": "po",
                    "new_base": "sources/localization/Xenko.Assets.Presentation.pot",
                },
                {
                    "filemask": "sources/localization/*/Xenko.Core.Presentation.*.po",
                    "file_format": "po",
                    "new_base": "sources/localization/Xenko.Core.Presentation.pot",
                },
                {
                    "filemask": "sources/localization/*/Xenko.GameStudio.*.po",
                    "file_format": "po",
                    "new_base": "sources/localization/Xenko.GameStudio.pot",
                },
            ],
        )

    def test_mono(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(["locale/en/strings.po", "locale/de/strings.po"]),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {"filemask": "locale/*/strings.po", "file_format": "po"},
                {
                    "filemask": "locale/*/strings.po",
                    "file_format": "po-mono",
                    "template": "locale/en/strings.po",
                },
            ],
        )

    def test_mono_language(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(["locale/cs_CZ/strings.po", "locale/de/strings.po"]),
            "cs_CZ",
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {"filemask": "locale/*/strings.po", "file_format": "po"},
                {
                    "filemask": "locale/*/strings.po",
                    "file_format": "po-mono",
                    "template": "locale/cs_CZ/strings.po",
                },
            ],
        )

    def test_filename(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(["locales/cs.po", "locales/de.po"]),
        )
        self.assert_discovery(
            discovery.discover(),
            [{"filemask": "locales/*.po", "file_format": "po"}],
        )

    def test_root(self) -> None:
        discovery = GettextDiscovery(self.get_finder(["en.po", "de.po"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {"filemask": "*.po", "file_format": "po"},
                {"filemask": "*.po", "file_format": "po-mono", "template": "en.po"},
            ],
        )

    def test_new_base(self) -> None:
        discovery = GettextDiscovery(self.get_finder(["foo.fr.po", "foo.po"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {"filemask": "foo.*.po", "new_base": "foo.po", "file_format": "po"},
                {
                    "filemask": "foo.*.po",
                    "template": "foo.po",
                    "new_base": "foo.po",
                    "file_format": "po-mono",
                },
            ],
        )

    def test_po_pot(self) -> None:
        discovery = GettextDiscovery(self.get_finder(["po/jasp_nl.po", "po/jasp.po"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "po/jasp_*.po",
                    "file_format": "po",
                    "new_base": "po/jasp.po",
                },
            ],
        )

    def test_po_many(self) -> None:
        test_file = TEST_DATA / "calibre.txt"
        filenames = test_file.read_text(encoding="utf-8").splitlines()
        discovery = GettextDiscovery(self.get_finder(filenames))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/catalogs.po",
                    "new_base": "translations/manual/catalogs.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/conversion.po",
                    "new_base": "translations/manual/conversion.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/creating_plugins.po",
                    "new_base": "translations/manual/creating_plugins.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/customize.po",
                    "new_base": "translations/manual/customize.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/db_api.po",
                    "new_base": "translations/manual/db_api.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/develop.po",
                    "new_base": "translations/manual/develop.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/diff.po",
                    "new_base": "translations/manual/diff.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/drm.po",
                    "new_base": "translations/manual/drm.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/edit.po",
                    "new_base": "translations/manual/edit.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/faq.po",
                    "new_base": "translations/manual/faq.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/function_mode.po",
                    "new_base": "translations/manual/function_mode.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/glossary.po",
                    "new_base": "translations/manual/glossary.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/gui.po",
                    "new_base": "translations/manual/gui.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/index.po",
                    "new_base": "translations/manual/index.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/metadata.po",
                    "new_base": "translations/manual/metadata.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/news.po",
                    "new_base": "translations/manual/news.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/news_recipe.po",
                    "new_base": "translations/manual/news_recipe.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/plugins.po",
                    "new_base": "translations/manual/plugins.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/polish.po",
                    "new_base": "translations/manual/polish.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/regexp.po",
                    "new_base": "translations/manual/regexp.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/regexp_quick_reference.po",
                    "new_base": "translations/manual/regexp_quick_reference.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/server.po",
                    "new_base": "translations/manual/server.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/simple_index.po",
                    "new_base": "translations/manual/simple_index.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/snippets.po",
                    "new_base": "translations/manual/snippets.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/sphinx.po",
                    "new_base": "translations/manual/sphinx.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/sub_groups.po",
                    "new_base": "translations/manual/sub_groups.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/template_lang.po",
                    "new_base": "translations/manual/template_lang.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/tutorials.po",
                    "new_base": "translations/manual/tutorials.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/typesetting_math.po",
                    "new_base": "translations/manual/typesetting_math.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/viewer.po",
                    "new_base": "translations/manual/viewer.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/virtual_libraries.po",
                    "new_base": "translations/manual/virtual_libraries.pot",
                },
                {
                    "file_format": "po",
                    "filemask": "translations/manual/*/xpath.po",
                    "new_base": "translations/manual/xpath.pot",
                },
            ],
        )


class NewBaseMatchingTest(DiscoveryTestCase):
    def test_case_distinct_gettext_directories(self) -> None:
        for translation, mask, templates in (
            ("cs.po", "*.po", {"Foo": "Upper.pot", "foo": "Lower.pot"}),
            ("deep/cs.po", "deep/*.po", {"Foo": "Upper.pot", "foo": "Lower.pot"}),
            (
                "cs/messages.po",
                "*/messages.po",
                {"Foo": "Messages.pot", "foo": "Messages.pot"},
            ),
        ):
            paths = [
                path
                for directory, template in templates.items()
                for path in (f"{directory}/{translation}", f"{directory}/{template}")
            ]
            for files in (paths, paths[::-1]):
                with self.subTest(translation=translation, files=files):
                    # Preserve case-sensitive repository paths on Windows too.
                    finder = Finder(
                        PurePosixPath(),
                        mock=(
                            [
                                (PurePosixPath(path), PurePosixPath(path), path)
                                for path in files
                            ],
                            [],
                        ),
                    )
                    self.assert_discovery(
                        GettextDiscovery(finder).discover(),
                        [
                            {
                                "filemask": f"{directory}/{mask}",
                                "file_format": "po",
                                "new_base": f"{directory}/{template}",
                            }
                            for directory, template in templates.items()
                        ],
                    )

    def test_case_distinct_translation_trees(self) -> None:
        for language in ("en", "cs"):
            paths = [f"{directory}/app_{language}.ts" for directory in ("Foo", "foo")]
            for files in (paths, paths[::-1]):
                with self.subTest(language=language, files=files):
                    # Model a case-sensitive repository on Windows as well.
                    finder = Finder(
                        PurePosixPath(),
                        mock=(
                            [
                                (PurePosixPath(path), PurePosixPath(path), path)
                                for path in files
                            ],
                            [],
                        ),
                    )
                    discovery = QtDiscovery(finder)
                    expected: list[ResultDict] = []
                    for directory in ("Foo", "foo"):
                        result: ResultDict = {
                            "filemask": f"{directory}/app_*.ts",
                            "file_format": "ts",
                            "new_base": f"{directory}/app_{language}.ts",
                        }
                        if language == "en":
                            result["template"] = result["new_base"]
                        expected.append(result)
                    self.assert_discovery(discovery.discover(), expected)

    def test_real_projects(self) -> None:
        # Representative filename samples, not complete repository snapshots.
        # Each fixture records its upstream repository and immutable revision.
        fixtures = json.loads((TEST_DATA / "new-base-projects.json").read_text())
        backends = {
            "ts": QtDiscovery,
            "po": GettextDiscovery,
            "resourcedictionary": ResourceDictionaryDiscovery,
        }
        for fixture in fixtures:
            for paths in (fixture["files"], fixture["files"][::-1]):
                with self.subTest(project=fixture["project"], paths=paths):
                    backend = backends[fixture["expected"][0]["file_format"]]
                    discovery = backend(self.get_finder(paths))
                    self.assert_discovery(discovery.discover(), fixture["expected"])

    def test_template_preference_respects_budget(self) -> None:
        discovery = QtDiscovery(self.get_finder(["App/app_ar.ts", "App/app_en.ts"]))
        discovery._set_run_discovery_budget(
            base_module.DiscoveryBudget(new_base_checks=0)
        )

        results = list(discovery.discover())

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["template"], "App/app_en.ts")
        self.assertNotIn("new_base", results[0])
        self.assertEqual(discovery._new_base_fallback_cache, {})
        self.assertEqual(discovery._new_base_candidates, {})

    def test_group_preference_does_not_use_partial_lookup(self) -> None:
        discovery = QtDiscovery(self.get_finder(["app_ar.ts", "app_de.ts"]))
        budget = base_module.DiscoveryBudget(new_base_checks=1)
        discovery._set_run_discovery_budget(budget)

        results = list(discovery.discover())

        self.assertEqual(len(results), 1)
        self.assertNotIn("new_base", results[0])
        self.assertEqual(budget.limit_reasons, {DiscoveryLimit.NEW_BASE_CHECKS})
        self.assertEqual(discovery._new_base_fallback_cache, {})
        self.assertEqual(discovery._new_base_candidates, {})

    def test_uppercase_directory_exact_and_fallback(self) -> None:
        discovery = GettextDiscovery(self.get_finder(["Locale/Messages.pot"]))
        for mask in ("Locale/*/Messages.po", "Locale/*/Other.po"):
            with self.subTest(mask=mask):
                result: ResultDict = {"filemask": mask}
                discovery.fill_in_new_base(result)
                self.assertEqual(result["new_base"], "Locale/Messages.pot")

    def test_root_template(self) -> None:
        discovery = QtDiscovery(self.get_finder(["ar.ts", "en.ts"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "*.ts",
                    "file_format": "ts",
                    "template": "en.ts",
                    "new_base": "en.ts",
                }
            ],
        )

    def test_exact_name_precedes_known_template(self) -> None:
        discovery = QtDiscovery(
            self.get_finder(["App/app_.ts", "App/app_cs.ts", "App/app_en.ts"])
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "App/app_*.ts",
                    "file_format": "ts",
                    "template": "App/app_en.ts",
                    "new_base": "App/app_.ts",
                }
            ],
        )

    def test_gettext_template_does_not_replace_pot(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(["locale/en.po", "locale/fr.po", "locale/messages.pot"])
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "locale/*.po",
                    "file_format": "po",
                    "new_base": "locale/messages.pot",
                },
                {
                    "filemask": "locale/*.po",
                    "file_format": "po-mono",
                    "template": "locale/en.po",
                    "new_base": "locale/messages.pot",
                },
            ],
        )


class QtTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = QtDiscovery(
            self.get_finder(
                [
                    "ts/cs.ts",
                    "ts/zh_CN.ts",
                    "lrc/translations/lrc_de.ts",
                    "lrc/translations/lrc_id.ts",
                    "quickevent/app/quickevent/quickevent.cs_CZ.ts",
                    "libqf/libqfqmlwidgets/libqfqmlwidgets.pl_PL.ts",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {"filemask": "ts/*.ts", "file_format": "ts", "new_base": "ts/cs.ts"},
                {
                    "filemask": "lrc/translations/lrc_*.ts",
                    "file_format": "ts",
                    "new_base": "lrc/translations/lrc_de.ts",
                },
                {
                    "filemask": "quickevent/app/quickevent/quickevent.*.ts",
                    "file_format": "ts",
                    "new_base": "quickevent/app/quickevent/quickevent.cs_CZ.ts",
                },
                {
                    "filemask": "libqf/libqfqmlwidgets/libqfqmlwidgets.*.ts",
                    "file_format": "ts",
                    "new_base": "libqf/libqfqmlwidgets/libqfqmlwidgets.pl_PL.ts",
                },
            ],
        )

    def test_exact_new_base_precedes_nearer_fallback(self) -> None:
        discovery = QtDiscovery(
            self.get_finder(
                [
                    "parent/child/app_fr.ts",
                    "parent/child/fallback.ts",
                    "parent/app_.ts",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "parent/child/app_*.ts",
                    "file_format": "ts",
                    "new_base": "parent/app_.ts",
                },
            ],
        )

    def test_validates_exact_source_outside_language_mask(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            child = root / "parent/child"
            child.mkdir(parents=True)
            (root / "parent/app_.ts").write_text(
                '<TS version="1.1"/>', encoding="utf-8"
            )
            (child / "app_fr.ts").write_text("<TS/>", encoding="utf-8")
            template = child / "app_en.ts"
            template.write_text("<TS/>", encoding="utf-8")
            expected: ResultDict = {
                "filemask": "parent/child/app_*.ts",
                "new_base": "parent/app_.ts",
                "file_format": "ts1",
            }
            finder = Finder(root)
            discovery = QtDiscovery(finder)
            self.assert_discovery(
                discovery.discover(),
                [{**expected, "template": "parent/child/app_en.ts"}],
            )
            template.write_text("export const value = 1;", encoding="utf-8")
            limited = QtDiscovery(finder)
            limited._set_run_sniff_budget(base_module.SniffBudget(None, 1))
            self.assert_discovery(limited.discover(), [expected])
            template.unlink()
            self.assert_discovery(discovery.discover(), [expected])

    def test_new_base_candidates_are_indexed_once(self) -> None:
        finder = self.get_finder(
            [f"d0/d1/d2/d3/comp{i}/en.ts" for i in range(1000)],
        )
        discovery = QtDiscovery(finder)

        with patch.object(
            finder, "_filter_mask_records", wraps=finder._filter_mask_records
        ) as filter_masks:
            results = list(discovery.discover())

        self.assertEqual(len(results), 1000)
        self.assertEqual(
            sum(call.args == ("*.ts",) for call in filter_masks.call_args_list),
            1,
        )

    def test_ts_version_without_root_element(self) -> None:
        for content in ("", '<?xml version="1.0"?>'):
            with self.subTest(content=content):
                self.assertIsNone(files_module._get_xml_root_version(content, "TS"))

    def test_ts_version_rejects_entity_declarations(self) -> None:
        self.assertIsNone(
            files_module._get_xml_root_version(
                """<!DOCTYPE TS [
<!ENTITY version "1.1">
]>
<TS version="&version;"></TS>
""",
                "TS",
            )
        )

    def test_ts_version_accepts_safe_character_references(self) -> None:
        self.assertEqual(
            files_module._get_xml_root_version(
                '<!DOCTYPE TS><TS version="1&#46;1"></TS>', "TS"
            ),
            "1.1",
        )

    def test_detects_ts_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "ts1").mkdir()
            (tmppath / "ts2").mkdir()
            (tmppath / "ts1/cs.ts").write_text(
                """<?build metadata?>
<!DOCTYPE TS>
<TS language="cs" version = '1.1'></TS>
""",
                encoding="utf-8",
            )
            (tmppath / "ts2/cs.ts").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<!-- <TS version="1.1"></TS> -->
<TS xmlns:x="urn:version='1.1'" version="2.1" language="cs"></TS>
""",
                encoding="utf-8",
            )

            results = QtDiscovery(Finder(tmppath)).discover()

            self.assert_discovery(
                results,
                [
                    {
                        "filemask": "ts1/*.ts",
                        "file_format": "ts1",
                        "new_base": "ts1/cs.ts",
                    },
                    {
                        "filemask": "ts2/*.ts",
                        "file_format": "ts",
                        "new_base": "ts2/cs.ts",
                    },
                ],
            )

    def test_detects_multibyte_ts_version_1(self) -> None:
        for encoding in ("utf-16", "utf-32"):
            with (
                self.subTest(encoding=encoding),
                tempfile.TemporaryDirectory() as tmpdir,
            ):
                tmppath = Path(tmpdir)
                (tmppath / "cs.ts").write_text(
                    f"""<?xml version="1.0" encoding="{encoding}"?>
<TS version="1.0"></TS>
""",
                    encoding=encoding,
                )

                self.assert_discovery(
                    QtDiscovery(Finder(tmppath)).discover(),
                    [
                        {
                            "filemask": "*.ts",
                            "file_format": "ts1",
                            "new_base": "cs.ts",
                        },
                    ],
                )

    def test_typescript_requires_an_explicit_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "cs.ts").write_text("export const value = 1;", encoding="utf-8")
            discovery = QtDiscovery(Finder(tmppath))

            self.assert_discovery(discovery.discover(), [])
            self.assert_discovery(discovery.discover(eager=True), [])
            self.assert_discovery(
                discovery.discover(hint="*.ts"),
                [
                    {
                        "filemask": "*.ts",
                        "file_format": "ts",
                        "new_base": "cs.ts",
                    },
                ],
            )

    def test_rejects_malformed_prolog(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "cs.ts").write_text(
                "<?build metadata?>" * 1000 + "not XML",
                encoding="utf-8",
            )

            self.assert_discovery(QtDiscovery(Finder(tmppath)).discover(), [])

    def test_missing_file_cannot_confirm_qt(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            path = root / "en.ts"
            path.touch()
            discovery = QtDiscovery(Finder(root))
            path.unlink()
            self.assert_discovery(discovery.discover(), [])

    def test_finds_versionless_catalog_beside_typescript(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "app_aa.ts").write_text("export const a = 1;", encoding="utf-8")
            (root / "app_en.ts").write_text("export const b = 2;", encoding="utf-8")
            (root / "app_fr.ts").write_text("<TS language='fr'/>", encoding="utf-8")
            discovery = QtDiscovery(Finder(root))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "app_*.ts",
                        "file_format": "ts",
                        "new_base": "app_fr.ts",
                    }
                ],
            )
            self.assert_discovery(
                discovery.discover(eager=True),
                [{"filemask": "*.ts", "file_format": "ts", "new_base": "app_fr.ts"}],
            )

    def test_validates_template_when_new_base_is_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "app_aa.ts").write_text("<TS/>", encoding="utf-8")
            (root / "app_fr.ts").write_text("<TS/>", encoding="utf-8")
            template = root / "app_en.ts"
            template.write_text("export const value = 1;", encoding="utf-8")
            discovery = QtDiscovery(Finder(root))
            result: ResultDict = {
                "filemask": "app_*.ts",
                "new_base": "app_aa.ts",
                "template": "app_en.ts",
            }
            self.assertTrue(
                discovery.include_candidate(
                    self.get_candidate(discovery, result), eager=False
                )
            )
            self.assertNotIn("template", result)
            self.assertEqual(result["new_base"], "app_aa.ts")
            template.unlink()
            result["template"] = "app_en.ts"
            self.assertTrue(
                discovery.include_candidate(
                    self.get_candidate(discovery, result), eager=False
                )
            )
            self.assertEqual(result["new_base"], "app_aa.ts")
            self.assertNotIn("template", result)

    def test_qt_validation_respects_sniff_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "en.ts").write_text("<TS/>", encoding="utf-8")
            discovery = QtDiscovery(Finder(root))
            discovery._set_run_sniff_budget(base_module.SniffBudget(0, 0))
            with patch.object(Finder, "open", side_effect=AssertionError):
                self.assert_discovery(discovery.discover(), [])
                self.assertEqual(len(list(discovery.discover(hint="*.ts"))), 1)

    def test_po_mono_template(self) -> None:
        discovery = GettextDiscovery(
            self.get_finder(
                [
                    "PoFiles/templates",
                    "PoFiles/templates/MdeMeta.pot",
                    "PoFiles/en/MdeMeta.po",
                    "PoFiles/de/MdeMeta.po",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "file_format": "po",
                    "filemask": "PoFiles/*/MdeMeta.po",
                    "new_base": "PoFiles/templates/MdeMeta.pot",
                },
                {
                    "file_format": "po-mono",
                    "filemask": "PoFiles/*/MdeMeta.po",
                    "new_base": "PoFiles/templates/MdeMeta.pot",
                    "template": "PoFiles/en/MdeMeta.po",
                },
            ],
        )


class AndroidTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = AndroidDiscovery(
            self.get_finder(
                [
                    "app/src/res/main/values/strings.xml",
                    "app/src/res/main/values-it/strings.xml",
                    "app/src/res/main/values-it/strings-other.xml",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "app/src/res/main/values-*/strings.xml",
                    "file_format": "aresource",
                    "template": "app/src/res/main/values/strings.xml",
                },
            ],
        )

    def test_names(self) -> None:
        discovery = AndroidDiscovery(
            self.get_finder(
                [
                    "app/src/res/main/values/strings-one.xml",
                    "app/src/res/main/values/foo_strings.xml",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "app/src/res/main/values-*/foo_strings.xml",
                    "template": "app/src/res/main/values/foo_strings.xml",
                    "file_format": "aresource",
                },
                {
                    "filemask": "app/src/res/main/values-*/strings-one.xml",
                    "template": "app/src/res/main/values/strings-one.xml",
                    "file_format": "aresource",
                },
            ],
        )

    def test_no_template_adjust_format(self) -> None:
        discovery = AndroidDiscovery(self.get_finder([]))
        result: ResultDict = {"filemask": "app/src/res/main/values-*/strings.xml"}
        discovery.adjust_format(self.get_candidate(discovery, result))
        self.assertEqual(result, {"filemask": "app/src/res/main/values-*/strings.xml"})

    def test_plural_file_is_moko_resource(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "app/src/res/main/values").mkdir(parents=True)
            (tmppath / "app/src/res/main/values-cs").mkdir(parents=True)
            content = '<resources><plural name="items"></plural></resources>'
            (tmppath / "app/src/res/main/values/strings.xml").write_text(content)
            (tmppath / "app/src/res/main/values-cs/strings.xml").write_text(content)

            discovery = AndroidDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "app/src/res/main/values-*/strings.xml",
                        "template": "app/src/res/main/values/strings.xml",
                        "file_format": "moko-resource",
                    },
                ],
            )


class MOKOTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = MOKODiscovery(
            self.get_finder(
                [
                    "app/src/res/main/values/strings.xml",
                    "app/src/res/main/values-it/strings.xml",
                    "app/src/res/main/values-it/strings-other.xml",
                    "src/commonMain/resources/MR/base/strings.xml",
                    "src/commonMain/resources/MR/base/plurals.xml",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "src/commonMain/resources/MR/*/plurals.xml",
                    "template": "src/commonMain/resources/MR/base/plurals.xml",
                    "file_format": "moko-resource",
                },
                {
                    "filemask": "src/commonMain/resources/MR/*/strings.xml",
                    "template": "src/commonMain/resources/MR/base/strings.xml",
                    "file_format": "moko-resource",
                },
            ],
        )


class OSXTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = OSXDiscovery(
            self.get_finder(
                [
                    "App/Resources/en.lproj/Localizable.strings",
                    "App/Resources/Base.lproj/Other.strings",
                    "App/Resources/ru.lproj/Third.strings",
                    "App/Resources/invalid.lproj/Fourth.strings",
                    "en.lproj/Root.strings",
                    "App/en.lproj/Nested/Skipped.strings",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "App/Resources/*.lproj/Localizable.strings",
                    "file_format": "strings",
                    "file_format_params": {"strings_encoding": "utf-8"},
                    "template": "App/Resources/en.lproj/Localizable.strings",
                },
                {
                    "filemask": "App/Resources/*.lproj/Other.strings",
                    "file_format": "strings",
                    "file_format_params": {"strings_encoding": "utf-8"},
                    "template": "App/Resources/Base.lproj/Other.strings",
                },
            ],
        )

    def test_pappl(self) -> None:
        discovery = OSXDiscovery(
            self.get_finder(
                [
                    "pappl/strings/de.strings",
                    "pappl/strings/en.strings",
                    "pappl/strings/ja.strings",
                    "pappl/strings/base.strings",
                    "pappl/strings/es.strings",
                    "pappl/strings/fr.strings",
                    "pappl/strings/it.strings",
                    "pappl/strings/ipp.strings",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "pappl/strings/*.strings",
                    "file_format": "strings",
                    "file_format_params": {"strings_encoding": "utf-8"},
                    "template": "pappl/strings/base.strings",
                },
            ],
        )

    def test_encoding_uses_non_generator_wildcard_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "App" / "Resources"
            base = root / "Base.lproj"
            target = root / "fr.lproj"
            base.mkdir(parents=True)
            target.mkdir()
            (base / "Localizable.strings").write_text('"hello" = "world";\n')
            (target / "Localizable.strings").write_bytes(
                b"\xff\xfe" + '"hello" = "monde";\n'.encode("utf-16-le")
            )
            discovery = OSXDiscovery(Finder(Path(tmpdir)))

            results = list(discovery.discover())

        self.assertEqual(
            results[0]["file_format_params"], {"strings_encoding": "utf-16"}
        )

    def test_base_template_preference(self) -> None:
        discovery = OSXDiscovery(self.get_finder([]))
        self.assertEqual(
            list(
                discovery.possible_templates("en", "App/Resources/*.lproj/Main.strings")
            ),
            [
                "App/Resources/Base.lproj/Main.strings",
                "App/Resources/en.lproj/Main.strings",
                "App/Resources/.lproj/Main.strings",
                "App/Resources/templates.lproj/Main.strings",
            ],
        )


class StringsdictTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = StringsdictDiscovery(
            self.get_finder(
                [
                    "App/Resources/en.lproj/Localizable.stringsdict",
                    "App/Resources/Base.lproj/Other.stringsdict",
                    "App/Resources/ru.lproj/Third.stringsdict",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "App/Resources/*.lproj/Localizable.stringsdict",
                    "file_format": "stringsdict",
                    "template": "App/Resources/en.lproj/Localizable.stringsdict",
                },
                {
                    "filemask": "App/Resources/*.lproj/Other.stringsdict",
                    "file_format": "stringsdict",
                    "template": "App/Resources/Base.lproj/Other.stringsdict",
                },
            ],
        )


class JavaTest(DiscoveryTestCase):
    def test_normalizes_encoding_after_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "gwt_en.properties").write_text("key[one]=one", encoding="utf-8")
            (root / "xwiki_en.properties").write_text(
                "# XWiki\nkey=value", encoding="utf-8"
            )
            discovery = JavaDiscovery(Finder(root))
            for name, file_format, expected in (
                ("gwt", "gwt", {"gwt_encoding": "utf-16"}),
                ("xwiki", "xwiki-java-properties", None),
            ):
                with self.subTest(file_format=file_format):
                    result: ResultDict = {
                        "filemask": f"{name}_*.properties",
                        "file_format_params": {"properties_encoding": "utf-16"},
                    }
                    with patch.object(discovery, "detect_encoding", return_value=None):
                        discovery.adjust_format(self.get_candidate(discovery, result))
                    self.assertEqual(result["file_format"], file_format)
                    self.assertEqual(result.get("file_format_params"), expected)

    def test_basic(self) -> None:
        discovery = JavaDiscovery(
            self.get_finder(
                [
                    "bundle/UIMessages_de.properties",
                    "bundle/UIMessages_fr.properties",
                    "bundle/UIMessages_ja.properties",
                    "bundle/UIMessages_nb_NO.properties",
                    "bundle/UIMessages.properties",
                    "bundle/UIMessages_ru.properties",
                    "bundle/UIMessages_zh.properties",
                    "bundle/FixedMessages.properties",
                    "bundle/Other_Messages.properties",
                    "length_1.properties",
                    "length_1_de.properties",
                    "foo_en.properties",
                    "foo_de.properties",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "bundle/UIMessages_*.properties",
                    "file_format": "properties",
                    "template": "bundle/UIMessages.properties",
                },
                {
                    "filemask": "length_1_*.properties",
                    "file_format": "properties",
                    "template": "length_1.properties",
                },
                {
                    "file_format": "properties",
                    "filemask": "foo_*.properties",
                    "template": "foo_en.properties",
                },
            ],
        )

    def test_gwt(self) -> None:
        class DetectionResult:
            encoding = "utf_16"

        class Detection:
            @staticmethod
            def best() -> DetectionResult:
                return DetectionResult()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "gwt").mkdir()
            content = (
                "cartItems=There are {0,number} items in your cart.\n"
                "cartItems[one]=There is {0,number} item in your cart.\n"
            )
            (tmppath / "gwt/messages.properties").write_text(content, encoding="utf-16")
            (tmppath / "gwt/messages_cs.properties").write_text(
                content, encoding="utf-16"
            )

            discovery = JavaDiscovery(Finder(tmppath))
            with patch.object(base_module, "from_bytes", return_value=Detection()):
                self.assert_discovery(
                    discovery.discover(),
                    [
                        {
                            "filemask": "gwt/messages_*.properties",
                            "file_format": "gwt",
                            "file_format_params": {"gwt_encoding": "utf-16"},
                            "template": "gwt/messages.properties",
                        },
                    ],
                )

    def test_xwiki_properties(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "xwiki").mkdir()
            content = "# XWiki Core localization\njob.status.success=Done.\n"
            (tmppath / "xwiki/messages.properties").write_text(content)
            (tmppath / "xwiki/messages_cs.properties").write_text(content)

            discovery = JavaDiscovery(Finder(tmppath))
            with patch.object(base_module, "from_bytes") as detect:
                self.assert_discovery(
                    discovery.discover(),
                    [
                        {
                            "filemask": "xwiki/messages_*.properties",
                            "file_format": "xwiki-java-properties",
                            "template": "xwiki/messages.properties",
                        },
                    ],
                )
            detect.assert_not_called()

    def test_xwiki_checkout_keeps_format_after_first_translation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "xwiki-app"
            resources = root / "src/main/resources"
            resources.mkdir(parents=True)
            for suffix in ("", "_fr"):
                bundle = resources / f"ApplicationResources{suffix}.properties"
                bundle.write_text("key=value", encoding="utf-8")
                self.assert_discovery(
                    JavaDiscovery(Finder(root)).discover(),
                    [
                        {
                            "filemask": "src/main/resources/ApplicationResources_*.properties",
                            "template": "src/main/resources/ApplicationResources.properties",
                            "file_format": "xwiki-java-properties",
                        }
                    ],
                )

    def test_xwiki_source_only_properties(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for module in ("xwiki-app", "xwiki-existing", "ordinary-app"):
                resources = root / module / "src/main/resources"
                resources.mkdir(parents=True)
                (resources / "ApplicationResources.properties").write_text(
                    "hello=world\n", encoding="utf-8"
                )
            (
                root
                / "xwiki-existing/src/main/resources/ApplicationResources_fr.properties"
            ).write_text("hello=bonjour\n", encoding="utf-8")
            results = JavaDiscovery(Finder(root)).discover()
            self.assert_discovery(
                results,
                [
                    {
                        "filemask": f"{module}/src/main/resources/ApplicationResources_*.properties",
                        "file_format": "xwiki-java-properties",
                        "template": f"{module}/src/main/resources/ApplicationResources.properties",
                    }
                    for module in ("xwiki-app", "xwiki-existing")
                ],
            )


class JoomlaTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = JoomlaDiscovery(
            self.get_finder(
                [
                    "public/lang/cs.ini",
                    "public/lang/ru.ini",
                    "public/lang/nl.ini",
                    "public/lang/rm.ini",
                    "public/lang/ca.ini",
                    "public/lang/en.ini",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "public/lang/*.ini",
                    "file_format": "joomla",
                    "template": "public/lang/en.ini",
                },
            ],
        )


class RESXTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = RESXDiscovery(
            self.get_finder(
                [
                    "App/Localization/AboutStrings.ar.resx",
                    "App/Localization/AboutStrings.resx",
                    "App/Localization/MainStrings.ar.resw",
                    "App/Localization/MainStrings.resw",
                    "App/Localization/OtherStrings.resx",
                    "App/Localization/Other.Strings.resx",
                    "App/Localization/SettingsStrings.fr.resx",
                    "App/Localization/ar/Resources.resw",
                    "App/Localization/en/Resources.resw",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "App/Localization/AboutStrings.*.resx",
                    "file_format": "resx",
                    "template": "App/Localization/AboutStrings.resx",
                },
                {
                    "filemask": "App/Localization/MainStrings.*.resw",
                    "file_format": "resx",
                    "template": "App/Localization/MainStrings.resw",
                },
                {
                    "filemask": "App/Localization/*/Resources.resw",
                    "file_format": "resx",
                    "template": "App/Localization/en/Resources.resw",
                },
                {
                    "file_format": "resx",
                    "filemask": "App/Localization/SettingsStrings.*.resx",
                },
            ],
        )


class ResourceDictionaryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = ResourceDictionaryDiscovery(
            self.get_finder(
                [
                    "Languages/de.xaml",
                    "Languages/en.xaml",
                    "Languages/pl.xaml",
                    "Languages/sk.xaml",
                    "Languages/tr.xaml",
                    "Languages/zh-cn.xaml",
                    "Languages/zh-tw.xaml",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "Languages/*.xaml",
                    "file_format": "resourcedictionary",
                    "template": "Languages/en.xaml",
                    "new_base": "Languages/en.xaml",
                },
            ],
        )


class XliffTest(DiscoveryTestCase):
    def test_adjust_format_without_matches(self) -> None:
        discovery = XliffDiscovery(self.get_finder([]))
        result: ResultDict = {"filemask": "ghost.xlf"}
        discovery.adjust_format(self.get_candidate(discovery, result))
        self.assertEqual(result, {"filemask": "ghost.xlf"})

    def test_existing_hint(self) -> None:
        discovery = XliffDiscovery(self.get_finder(["ghost.xlf"]))
        for hint in ("ghost.xlf", "*.xlf"):
            with self.subTest(hint=hint):
                self.assertEqual(
                    [item.result for item in discovery.get_masks(hint=hint)],
                    [{"filemask": hint}],
                )

    def test_basic(self) -> None:
        discovery = XliffDiscovery(
            self.get_finder(["locales/cs.xliff", "locales/en.xliff"]),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "locales/*.xliff",
                    "file_format": "xliff",
                    "template": "locales/en.xliff",
                },
            ],
        )

    def test_short(self) -> None:
        discovery = XliffDiscovery(
            self.get_finder(
                [
                    "locales/cs.xlf",
                    "locales/en.xlf",
                    "otherlocales/cs/main.xlf",
                    "otherlocales/cs/help.xlf",
                    "length_1.properties.xlf",
                    "length_1_de.properties.xlf",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "locales/*.xlf",
                    "file_format": "xliff",
                    "template": "locales/en.xlf",
                },
                {"filemask": "otherlocales/*/main.xlf", "file_format": "xliff"},
                {"filemask": "otherlocales/*/help.xlf", "file_format": "xliff"},
                {"filemask": "length_1_*.properties.xlf", "file_format": "xliff"},
            ],
        )


class WebExtensionTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = WebExtensionDiscovery(
            self.get_finder(["_locales/cs/messages.json", "_locales/en/messages.json"]),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "_locales/*/messages.json",
                    "file_format": "webextension",
                    "template": "_locales/en/messages.json",
                },
            ],
        )


class JSONDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = JSONDiscovery(
            self.get_finder(
                [
                    "tr/wizard-nl_BE.json",
                    "tr/wizard-fr.json",
                    "tr/wizard-en.json",
                    "tr/register-en.json",
                    "tr/register-sk.json",
                    "tr/recordings-en.json",
                    "sa/profiles/Generic/snmp_metrics/interface_errors_in.json",
                    "Source/JavaScriptCore/inspector/protocol/Canvas.json",
                    "Source/JavaScriptCore/inspector/protocol/Target.json",
                    "Source/JavaScriptCore/inspector/protocol/Console.json",
                    "data/cs/strings.json",
                    "data/strings.json",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "tr/wizard-*.json",
                    "file_format": "json-nested",
                    "template": "tr/wizard-en.json",
                },
                {
                    "filemask": "tr/register-*.json",
                    "file_format": "json-nested",
                    "template": "tr/register-en.json",
                },
                {
                    "filemask": "tr/recordings-*.json",
                    "file_format": "json-nested",
                    "template": "tr/recordings-en.json",
                },
                {
                    "filemask": "data/*/strings.json",
                    "file_format": "json-nested",
                    "template": "data/strings.json",
                },
            ],
        )

    def test_shell_chars(self) -> None:
        discovery = JSONDiscovery(
            self.get_finder(
                [
                    "src/app/[locale]/_translations/en.json",
                    "src/app/[locale]/_translations/de.json",
                    "src/app/[locale]/_translations/cs.json",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "src/app/[locale]/_translations/*.json",
                    "file_format": "json-nested",
                    "template": "src/app/[locale]/_translations/en.json",
                },
            ],
        )

    def test_json_data(self) -> None:
        """
        Test discovery on huge list of JSON files.

        Based on Cataclysm-DDA, see
        https://github.com/WeblateOrg/translation-finder/issues/54
        """
        test_file = TEST_DATA / "catalysm.txt"
        filenames = test_file.read_text(encoding="utf-8").splitlines()
        discovery = JSONDiscovery(self.get_finder(filenames))
        # This has many false positives, but most of them come from
        # filename starting with language code what is something we generally want
        # to detect
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_car_dealership.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_car_showroom.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_city_dump_small.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_gardening_allotment.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_internet_cafe.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_market_small.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_open_sewer_small.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_private_park.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_public_art_piece.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_public_space.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_sex_shop.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/*_tire_shop.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/house/house05_*.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/mi-go/*-go_encampment.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/mi-go/*-go_nested.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/mi-go/*-go_scout_tower.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen/refugee_center/rc_grounds_*.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/mapgen_palettes/*-go_palette.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/monstergroups/*-go.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/monsters/*-go.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/npcs/*_trait_groups.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/npcs/*_traits.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/npcs/holdouts/*_Lapin.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/json/npcs/prisoners/*-go_prisoners.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/mods/more_classes_scenarios/*_classes.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/mods/more_classes_scenarios/*_scenarios.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/mods/more_classes_scenarios/*_locations.json",
                },
                {
                    "file_format": "json-nested",
                    "filemask": "data/names/*.json",
                    "template": "data/names/en.json",
                },
            ],
        )

    def test_nested_detection_edge_cases(self) -> None:
        discovery = JSONDiscovery(self.get_finder([]))

        self.assertEqual(
            discovery.detect_dict({"message": {"hash": "sha1", "message": "Hello"}}),
            "go-i18n-json-v2",
        )
        self.assertIsNone(discovery.detect_dict({"translations": ["Missing key"]}))
        self.assertIsNone(discovery.detect_dict({1: "Non-string key"}))
        self.assertIsNone(discovery.detect_dict({"outer": {"inner": 1}, "plain": 1}))

    def test_nested_detection_deep_dict(self) -> None:
        discovery = JSONDiscovery(self.get_finder([]))
        nested: dict[str, object] = {"count_plural": "{{ count }} messages"}
        for _ in range(2000):
            nested = {"a": nested}

        self.assertEqual(discovery.detect_dict(nested), "i18next")

    def test_nested_detection_limits_depth(self) -> None:
        discovery = JSONDiscovery(self.get_finder([]))
        nested: dict[str, object] = {"count_plural": "{{ count }} messages"}
        for _ in range(files_module.JSON_DETECT_MAX_DEPTH + 1):
            nested = {"a": nested}

        self.assertEqual(discovery._detect_dict_with_status(nested), (None, True))

    def test_nested_detection_limits_dicts(self) -> None:
        discovery = JSONDiscovery(self.get_finder([]))
        data = {
            f"k{index}": {"a": 1} for index in range(files_module.JSON_DETECT_MAX_DICTS)
        }

        self.assertEqual(discovery._detect_dict_with_status(data), (None, True))

    def test_nested_detection_limits_wide_dict(self) -> None:
        discovery = JSONDiscovery(self.get_finder([]))
        data = {
            f"k{index}": "value"
            for index in range(files_module.JSON_DETECT_MAX_ENTRIES)
        }

        self.assertEqual(discovery._detect_dict_with_status(data), ("json", False))
        data["extra"] = "value"

        with patch.object(
            discovery,
            "_detect_i18next_format",
            wraps=discovery._detect_i18next_format,
        ) as inspect:
            self.assertEqual(discovery._detect_dict_with_status(data), (None, True))

        self.assertEqual(inspect.call_count, files_module.JSON_DETECT_MAX_ENTRIES)

    def test_template_less_dense_json_keeps_incomplete_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            data = {
                f"k{index}": {"a": 1}
                for index in range(files_module.JSON_DETECT_MAX_DICTS)
            }
            (root / "dense-cs.json").write_text(json.dumps(data), encoding="utf-8")
            discovery = JSONDiscovery(Finder(root))

            self.assert_discovery(
                discovery.discover(),
                [{"filemask": "dense-*.json", "file_format": "json-nested"}],
            )

    def test_template_dense_json_keeps_generic_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            data = {
                f"k{index}": {"a": 1}
                for index in range(files_module.JSON_DETECT_MAX_DICTS)
            }
            for name in ("en.json", "cs.json"):
                (root / name).write_text(json.dumps(data), encoding="utf-8")
            discovery = JSONDiscovery(Finder(root))

            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "*.json",
                        "file_format": "json-nested",
                        "template": "en.json",
                    },
                ],
            )

    def test_nested_detection_cyclic_dict(self) -> None:
        discovery = JSONDiscovery(self.get_finder([]))
        nested: dict[str, object] = {}
        nested["a"] = nested

        self.assertIsNone(discovery.detect_dict(nested))

    def test_adjust_format_recursion_error_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.json").write_text("{}", encoding="utf-8")
            discovery = JSONDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.json",
                "file_format": "json-nested",
                "template": "en.json",
            }

            with (
                patch.object(
                    files_module.json,
                    "loads",
                    side_effect=RecursionError("too deep"),
                ),
                self.assertWarnsRegex(UserWarning, "Could not parse JSON: too deep"),
            ):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(
            result,
            {
                "filemask": "*.json",
                "file_format": "json-nested",
                "template": "en.json",
            },
        )

    def test_read_json_data_recursion_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.json").write_text("{}", encoding="utf-8")
            discovery = JSONDiscovery(Finder(tmppath))

            with patch.object(
                files_module.json,
                "loads",
                side_effect=RecursionError("too deep"),
            ):
                self.assertIsNone(discovery.read_json_data(Path("en.json")))

    def test_deeply_nested_json_does_not_crash_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            content = '{"a":' * 2000 + "1" + "}" * 2000
            (tmppath / "en.json").write_text(content, encoding="utf-8")
            (tmppath / "cs.json").write_text(content, encoding="utf-8")
            discovery = JSONDiscovery(Finder(tmppath))

            results = list(discovery.discover())

        self.assert_discovery(
            results,
            [
                {
                    "filemask": "*.json",
                    "file_format": "json-nested",
                    "template": "en.json",
                },
            ],
        )

    def test_template_less_bilingual_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "bi-cs.json").write_text(
                json.dumps({"Hello": "Ahoj"}),
                encoding="utf-8",
            )

            discovery = JSONDiscovery(Finder(tmppath))

            self.assert_discovery(
                discovery.discover(),
                [{"filemask": "bi-*.json", "file_format": "json-nested"}],
            )

    def test_template_less_large_bilingual_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "large-cs.json").write_text(
                json.dumps({"Hello": "Ahoj", "Padding": "x" * 70000}),
                encoding="utf-8",
            )

            discovery = JSONDiscovery(Finder(tmppath))

            self.assert_discovery(
                discovery.discover(),
                [{"filemask": "large-*.json", "file_format": "json-nested"}],
            )

    def test_template_less_fixture_content_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "cy_natural_1.json").write_text(
                json.dumps([{"model": "app.model", "fields": {"name": "Hello"}}]),
                encoding="utf-8",
            )

            discovery = JSONDiscovery(Finder(tmppath))

            self.assert_discovery(discovery.discover(), [])

    def test_list_without_id_keeps_nested_format(self) -> None:
        for value in ("Hello", 1, None):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmpdir:
                tmppath = Path(tmpdir)
                (tmppath / "en.json").write_text(json.dumps([value]))
                (tmppath / "cs.json").write_text(json.dumps([value]))

                discovery = JSONDiscovery(Finder(tmppath))
                self.assert_discovery(
                    discovery.discover(),
                    [
                        {
                            "filemask": "*.json",
                            "file_format": "json-nested",
                            "template": "en.json",
                        },
                    ],
                )


class TransifexDirectoryTest(DiscoveryTestCase):
    def test_config_directory_matching(self) -> None:
        for directory in ("atx", "docs/atx", "ATX", ".tx", "docs/.tx"):
            with (
                self.subTest(directory=directory),
                tempfile.TemporaryDirectory() as tmpdir,
            ):
                root = Path(tmpdir)
                config_dir = root / directory
                config_dir.mkdir(parents=True)
                (config_dir / "config").write_text(
                    "[translation]\n"
                    "file_filter = po/<lang>.po\n"
                    "source_file = po/messages.pot\n"
                    "type = PO\n",
                    encoding="utf-8",
                )
                (root / "po").mkdir()
                for filename in ("cs.po", "messages.pot"):
                    (root / "po" / filename).write_text(
                        'msgid ""\nmsgstr ""\n\n', encoding="utf-8"
                    )

                discovery = TransifexDiscovery(Finder(root))
                expected: list[ResultDict] = []
                if config_dir.name == ".tx":
                    expected.append(
                        {
                            "name": "translation",
                            "filemask": "po/*.po",
                            "file_format": "po",
                            "new_base": "po/messages.pot",
                        }
                    )
                self.assert_discovery(discovery.discover(), expected)


class TransifexLineLimitTest(DiscoveryTestCase):
    def test_config_total_line_limit(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(transifex_module, "TRANSIFEX_CONFIG_TOTAL_MAX_LINES", 6),
        ):
            root = Path(tmpdir)
            for name in ("a", "b", "c"):
                path = root / name / ".tx" / "config"
                path.parent.mkdir(parents=True)
                path.write_bytes(
                    f"[{name}]\r\nfile_filter={name}/<lang>.po\rtype=PO".encode()
                )
                (root / name / "cs.po").touch()
            backend = TransifexDiscovery(Finder(root))
            self.assertEqual(
                [c.result["name"] for c in backend.get_masks()], ["a", "b"]
            )
            # A partial second file must not supply a resource or allow a retry.
            second = root / "b" / ".tx" / "config"
            with second.open("ab") as handle:
                handle.write(b"\n# comment\n")
            for eager in (False, True):
                results = api_module.discover(
                    root, eager=eager, limits=api_module.DiscoveryLimits.unlimited()
                )
                self.assertFalse(results.truncated)
                self.assertEqual(
                    [r["name"] for r in results if r.meta["origin"] == "Transifex"],
                    ["a"],
                )
                self.assertTrue(
                    any(r.meta["discovery"] == "GettextDiscovery" for r in results)
                )

    def test_oversized_line_charges_rest_of_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for name in ("a", "b"):
                (root / name / ".tx").mkdir(parents=True)
            oversized = "x" * (transifex_module.TRANSIFEX_CONFIG_MAX_LINE_BYTES + 1)
            (root / "a/.tx/config").write_text(f"{oversized}\n# comment\n\n")
            (root / "b/.tx/config").write_text(
                "[valid]\nfile_filter=<lang>.po\ntype=PO\n"
            )
            backend = TransifexDiscovery(Finder(root))
            for limit, expected in ((5, []), (6, ["valid"])):
                with (
                    self.subTest(limit=limit),
                    patch.object(
                        transifex_module, "TRANSIFEX_CONFIG_TOTAL_MAX_LINES", limit
                    ),
                ):
                    self.assertEqual(
                        [c.result["name"] for c in backend.get_masks()], expected
                    )

    def test_config_line_limit_before_parsing(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(transifex_module, "TRANSIFEX_CONFIG_TOTAL_MAX_LINES", 3),
            patch.object(transifex_module, "TransifexConfig") as parser,
        ):
            root = Path(tmpdir)
            path = root / ".tx" / "config"
            path.parent.mkdir()
            for line in ("-=\n", "key=value\n", "malformed\n", "\n"):
                path.write_text(line * 4)
                self.assertEqual(list(TransifexDiscovery(Finder(root)).get_masks()), [])
            parser.assert_not_called()


class TransifexTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = TransifexDiscovery(self.get_real_finder())
        results = list(discovery.discover())
        self.assert_discovery(
            results,
            [
                {
                    "filemask": "locales/*.po",
                    "file_format": "po",
                    "new_base": "locales/messages.pot",
                    "name": "translation",
                },
                {
                    "file_format": "aresource",
                    "filemask": "app/src/res/main/values-*/strings.xml",
                    "name": "android",
                    "template": "app/src/res/main/values/strings.xml",
                },
                {
                    "filemask": "po/*.po",
                    "file_format": "po",
                    "new_base": "po/messages.pot",
                    "name": "implicit",
                },
                {
                    "file_format": "po",
                    "filemask": "other/locales/*.po",
                    "new_base": "other/locales/messages.pot",
                    "name": "auto",
                },
            ],
        )
        self.assertEqual(results[0].meta["discovery"], "TransifexDiscovery")
        self.assertEqual(results[0].meta["origin"], "Transifex")

    def test_windows_paths(self) -> None:
        """Test that Windows-style paths are normalized to Unix-style paths."""
        discovery = TransifexDiscovery(Finder(TEST_DATA / "windows_paths"))
        results = list(discovery.discover())
        self.assert_discovery(
            results,
            [
                {
                    "filemask": "po/*.po",
                    "file_format": "po",
                    "new_base": "po/hexchat.pot",
                    "name": "hexchat.main",
                },
                {
                    "file_format": "aresource",
                    "filemask": "app/src/res/main/values-*/strings.xml",
                    "name": "windows_android",
                    "template": "app/src/res/main/values/strings.xml",
                },
            ],
        )

    def test_invalid_utf8_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / ".tx").mkdir()
            (root / ".tx" / "config").write_bytes(b"\xff")

            discovery = TransifexDiscovery(Finder(root))

            self.assert_discovery(discovery.discover(), [])

    def test_oversized_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / ".tx").mkdir()
            (root / ".tx" / "config").write_text(
                """
[translation]
file_filter = locales/<lang>.po
source_file = locales/messages.pot
type = PO
""",
                encoding="utf-8",
            )

            discovery = TransifexDiscovery(Finder(root))

            with patch.object(transifex_module, "TRANSIFEX_CONFIG_MAX_BYTES", 4):
                self.assert_discovery(discovery.discover(), [])

    def test_oversized_config_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / ".tx").mkdir()
            (root / ".tx" / "config").write_text(
                "[translation]\nfile_filter = " + " " * 64 + "invalid\n",
                encoding="utf-8",
            )

            discovery = TransifexDiscovery(Finder(root))

            with patch.object(transifex_module, "TRANSIFEX_CONFIG_MAX_LINE_BYTES", 32):
                self.assert_discovery(discovery.discover(), [])

    def test_config_file_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for position in range(3):
                config_dir = root / str(position) / ".tx"
                config_dir.mkdir(parents=True)
                (config_dir / "config").write_text(
                    f"""
[translation-{position}]
file_filter = locales/{position}/<lang>.po
type = PO
""",
                    encoding="utf-8",
                )

            discovery = TransifexDiscovery(Finder(root))

            with patch.object(transifex_module, "TRANSIFEX_CONFIG_MAX_FILES", 2):
                self.assertEqual(
                    [candidate.result["name"] for candidate in discovery.get_masks()],
                    ["translation-0", "translation-1"],
                )

    def test_unreadable_config_consumes_file_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for position in range(2):
                config_dir = root / str(position) / ".tx"
                config_dir.mkdir(parents=True)
                (config_dir / "config").touch()

            discovery = TransifexDiscovery(Finder(root))

            with (
                patch.object(transifex_module, "TRANSIFEX_CONFIG_MAX_FILES", 1),
                patch.object(discovery.finder, "open", side_effect=OSError) as mocked,
            ):
                self.assertEqual(list(discovery.get_masks()), [])
            mocked.assert_called_once()

    def test_config_total_byte_limit_skips_files_that_do_not_fit(self) -> None:
        configs = {
            "a": b"[first]\nfile_filter = locales/first/<lang>.po\ntype = PO\n",
            "b": b"[second]\nfile_filter = locales/second/<lang>.po\ntype = PO\n"
            + b"# padding\n" * 10,
            "c": b"[third]\nfile_filter = locales/third/<lang>.po\ntype = PO\n",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for directory, content in configs.items():
                config_dir = root / directory / ".tx"
                config_dir.mkdir(parents=True)
                (config_dir / "config").write_bytes(content)

            discovery = TransifexDiscovery(Finder(root))
            total_bytes = len(configs["a"]) + len(configs["c"])

            with patch.object(
                transifex_module, "TRANSIFEX_CONFIG_TOTAL_MAX_BYTES", total_bytes
            ):
                self.assertEqual(
                    [candidate.result["name"] for candidate in discovery.get_masks()],
                    ["first", "third"],
                )

    def test_zero_result_config_consumes_total_byte_limit(self) -> None:
        attack = b"[s0]\n[s1]\n"
        valid = b"[translation]\nfile_filter = locales/<lang>.po\ntype = PO\n"
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for directory, content in (("a", attack), ("b", valid)):
                config_dir = root / directory / ".tx"
                config_dir.mkdir(parents=True)
                (config_dir / "config").write_bytes(content)

            discovery = TransifexDiscovery(Finder(root))

            with patch.object(
                transifex_module,
                "TRANSIFEX_CONFIG_TOTAL_MAX_BYTES",
                len(attack),
            ):
                self.assertEqual(list(discovery.get_masks()), [])

    def test_config_io_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / ".tx").mkdir()
            (root / ".tx" / "config").touch()
            discovery = TransifexDiscovery(Finder(root))

            with patch.object(discovery.finder, "open", side_effect=OSError):
                self.assert_discovery(discovery.discover(), [])

    def test_unicode_properties(self) -> None:
        config = RawConfigParser()
        config.read_string(
            """
[unicode]
file_filter = java/<lang>.properties
source_file = java/messages.properties
source_lang = en
type = UNICODEPROPERTIES
"""
        )
        discovery = TransifexDiscovery(self.get_finder([]))
        self.assertEqual(
            discovery.extract_section("unicode", config["unicode"]),
            {
                "name": "unicode",
                "filemask": "java/*.properties",
                "file_format": "properties",
                "file_format_params": {"properties_encoding": "utf-8"},
                "template": "java/messages.properties",
            },
        )

    def test_mdx_extension_fallback(self) -> None:
        config = RawConfigParser()
        config.read_string(
            """
[mdx]
file_filter = docs/<lang>.mdx
source_file = docs/en.mdx
"""
        )
        discovery = TransifexDiscovery(self.get_finder([]))
        self.assertEqual(
            discovery.extract_section("mdx", config["mdx"]),
            {
                "name": "mdx",
                "filemask": "docs/*.mdx",
                "file_format": "mdx",
                "template": "docs/en.mdx",
            },
        )

    def test_section_without_source_file(self) -> None:
        config = RawConfigParser()
        config.read_string(
            """
[nosource]
file_filter = locales/<lang>.po
type = PO
"""
        )
        discovery = TransifexDiscovery(self.get_finder([]))
        self.assertEqual(
            discovery.extract_section("nosource", config["nosource"]),
            {
                "name": "nosource",
                "filemask": "locales/*.po",
                "file_format": "po",
            },
        )

    def test_reject_unsafe_file_filter(self) -> None:
        discovery = TransifexDiscovery(self.get_finder([]))
        for file_filter in (
            "../../*.po",
            "/absolute/*.po",
            "C:/tmp/*.po",
            "C:tmp/*.po",
            "..\\..\\*.po",
            "\n    /absolute/*.po",
            "\n    ../../*.po",
        ):
            with self.subTest(file_filter=file_filter):
                config = RawConfigParser()
                config.read_string(
                    f"""
[unsafe]
file_filter = {file_filter}
type = PO
"""
                )
                self.assertIsNone(discovery.extract_section("unsafe", config["unsafe"]))

    def test_reject_unsafe_source_file(self) -> None:
        discovery = TransifexDiscovery(self.get_finder([]))
        for source_file in (
            "../../messages.pot",
            "/etc/passwd",
            "C:/tmp/messages.pot",
            "C:tmp/messages.pot",
            "..\\..\\messages.pot",
            "\n    /etc/passwd",
            "\n    ../../messages.pot",
        ):
            with self.subTest(source_file=source_file):
                config = RawConfigParser()
                config.read_string(
                    f"""
[unsafe]
file_filter = locales/<lang>.po
source_file = {source_file}
type = PO
"""
                )
                self.assertIsNone(discovery.extract_section("unsafe", config["unsafe"]))

    def test_po_source_file(self) -> None:
        config = RawConfigParser()
        config.read_string(
            """
[django]
file_filter = django/conf/locale/<lang>/LC_MESSAGES/django.po
source_file = django/conf/locale/en/LC_MESSAGES/django.po
source_lang = en
type = PO
"""
        )
        discovery = TransifexDiscovery(self.get_finder([]))
        self.assertEqual(
            discovery.extract_section("django", config["django"]),
            {
                "name": "django",
                "filemask": "django/conf/locale/*/LC_MESSAGES/django.po",
                "file_format": "po",
                "template": "django/conf/locale/en/LC_MESSAGES/django.po",
            },
        )

    def test_po_source_file_discover(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / ".tx").mkdir()
            (root / ".tx" / "config").write_text(
                """
[django]
file_filter = django/conf/locale/<lang>/LC_MESSAGES/django.po
source_file = django/conf/locale/en/LC_MESSAGES/django.po
source_lang = en
type = PO
""",
                encoding="utf-8",
            )
            source_dir = root / "django/conf/locale/en/LC_MESSAGES"
            source_dir.mkdir(parents=True)
            (source_dir / "django.po").write_text("", encoding="utf-8")

            discovery = TransifexDiscovery(Finder(root))

            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "name": "django",
                        "filemask": "django/conf/locale/*/LC_MESSAGES/django.po",
                        "file_format": "po",
                        "new_base": "django/conf/locale/en/LC_MESSAGES/django.po",
                        "language_regex": "^(?!en$).+$",
                    },
                    {
                        "name": "django",
                        "filemask": "django/conf/locale/*/LC_MESSAGES/django.po",
                        "file_format": "po-mono",
                        "template": "django/conf/locale/en/LC_MESSAGES/django.po",
                    },
                ],
            )

    def test_po_language_regex_from_source_file(self) -> None:
        self.assertEqual(
            TransifexDiscovery.get_language_regex(
                "django/conf/locale/*/LC_MESSAGES/django.po",
                "django/conf/locale/en_GB/LC_MESSAGES/django.po",
            ),
            "^(?!en_GB$).+$",
        )

    def test_language_regex_rejects_invalid_masks_and_sources(self) -> None:
        checks = (
            ("locales/messages.po", "locales/en.po"),
            ("locales/**.po", "locales/en.po"),
            ("locales/*.po", "locale/en.po"),
            ("locales/*.po", "locales/.po"),
            ("locales/*", "locales/en/messages.po"),
        )
        for filemask, source_file in checks:
            with self.subTest(filemask=filemask, source_file=source_file):
                self.assertIsNone(
                    TransifexDiscovery.get_language_regex(filemask, source_file)
                )

    def test_reject_file_filter_without_exactly_one_wildcard(self) -> None:
        discovery = TransifexDiscovery(self.get_finder([]))
        for file_filter in (
            "locales/messages.po",
            "locales/<lang>*.po",
            "locales/<lang>/<lang>.po",
            "locales/" + "*" * 100 + ".po",
        ):
            with self.subTest(file_filter=file_filter):
                config = RawConfigParser()
                config.read_string(
                    f"""
[invalid]
file_filter = {file_filter}
type = PO
"""
                )
                self.assertIsNone(
                    discovery.extract_section("invalid", config["invalid"])
                )


class TransifexSourcePathTest(DiscoveryTestCase):
    @skipUnless(sys.platform != "win32", "Requires symlink support")  # pragma: no cover
    def test_source_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            parent = Path(tmpdir)
            root = parent / "repo"
            (root / ".tx").mkdir(parents=True)
            (root / "cs.po").touch()
            (root / "en.po").touch()
            (parent / "outside.pot").touch()
            (root / "external.pot").symlink_to(parent / "outside.pot")
            (root / "internal.po").symlink_to(root / "en.po")
            (root / "broken.po").symlink_to(root / "missing.po")
            (root / "linked").symlink_to(parent, target_is_directory=True)
            for source in (
                "external.pot",
                "internal.po",
                "broken.po",
                "linked\\outside.pot",
                "linked/missing.po",
            ):
                with self.subTest(source=source):
                    (root / ".tx" / "config").write_text(
                        f"[unsafe]\nfile_filter=<lang>.po\nsource_file={source}\ntype=PO\n"
                        "[safe]\nfile_filter=safe/<lang>.po\nsource_file=missing.pot\ntype=PO\n"
                    )
                    (root / "safe").mkdir(exist_ok=True)
                    (root / "safe" / "cs.po").touch()
                    results = api_module.discover(root)
                    self.assertEqual(
                        [r["name"] for r in results if r.meta["origin"] == "Transifex"],
                        ["safe"],
                    )

    def test_source_components(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "po").mkdir()
            (root / "po" / "en.po").touch()
            backend = TransifexDiscovery(Finder(root))
            for source in ("po/en.po", "po/missing.po", "missing/en.po"):
                self.assertTrue(backend._is_safe_source(source))
            for source in ("po", ".", "po/en.po/file", "po/C:en.po", "po/\x00"):
                self.assertFalse(backend._is_safe_source(source))
            with patch.object(Path, "lstat", side_effect=PermissionError):
                self.assertFalse(backend._is_safe_source("po/en.po"))
            with patch.object(
                Path,
                "lstat",
                return_value=SimpleNamespace(
                    st_file_attributes=FILE_ATTRIBUTE_REPARSE_POINT, st_mode=S_IFDIR
                ),
            ):
                self.assertFalse(backend._is_safe_source("po/en.po"))

    def test_mock_source_avoids_filesystem(self) -> None:
        backend = TransifexDiscovery(self.get_finder([]))
        with patch.object(Path, "lstat", side_effect=AssertionError):
            self.assertTrue(backend._is_safe_source("po/en.po"))


class AppStoreDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = AppStoreDiscovery(
            self.get_finder(
                [
                    "metadata/en-AU/short_description.txt",
                    "metadata/en-US/short_description.txt",
                    "private/metadata/en-AU/changelogs/10000.txt",
                    "short_description.txt",
                ],
                ["metadata/en-AU", "metadata/en-US", "private/metadata/en-AU"],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "metadata/*",
                    "file_format": "appstore",
                    "template": "metadata/en-US",
                },
                {
                    "filemask": "private/metadata/*",
                    "file_format": "appstore",
                    "template": "private/metadata/en-AU",
                },
            ],
        )

    def test_eager(self) -> None:
        discovery = AppStoreDiscovery(
            self.get_finder(
                ["fastlane/metadata/en-US/short_description.txt"],
                ["fastlane/metadata/en-US"],
            ),
        )
        self.assert_discovery(
            discovery.discover(eager=True),
            [
                {
                    "filemask": "fastlane/metadata/*",
                    "file_format": "appstore",
                    "template": "fastlane/metadata/en-US",
                },
            ],
        )

    def test_hint(self) -> None:
        discovery = AppStoreDiscovery(
            self.get_finder(["create-component/en.html"], ["create-component"]),
        )
        self.assert_discovery(
            discovery.discover(hint="create-component/*.html"),
            [],
        )


class FluentDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = FluentDiscovery(
            self.get_finder(
                [
                    "browser/locales/en-US/browser/component/file.ftl",
                    "browser/locales/cs-CS/browser/component/file.ftl",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "browser/locales/*/browser/component/file.ftl",
                    "file_format": "fluent",
                    "template": "browser/locales/en-US/browser/component/file.ftl",
                },
            ],
        )

    def test_non_english_aliases(self) -> None:
        discovery = FluentDiscovery(self.get_finder([]))
        self.assertEqual(discovery.get_language_aliases("cs"), ["cs"])


class YAMLDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = YAMLDiscovery(
            self.get_finder(
                ["translations/en/messages.en.yml", "translations/de/messages.de.yml"],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "translations/*/messages.*.yml",
                    "file_format": "yaml",
                    "template": "translations/en/messages.en.yml",
                },
            ],
        )

    def test_workflows(self) -> None:
        discovery = YAMLDiscovery(
            self.get_finder(
                [
                    ".github/workflows/json.yml",
                    ".github/workflows/pr-validator.yml",
                    ".github/workflows/ccpp.yml",
                ],
            ),
        )
        self.assert_discovery(discovery.discover(), [])

    def test_no_template_adjust_format(self) -> None:
        discovery = YAMLDiscovery(self.get_finder([]))
        result: ResultDict = {"filemask": "translations/*.yml"}
        discovery.adjust_format(self.get_candidate(discovery, result))
        self.assertEqual(result, {"filemask": "translations/*.yml"})

    def test_ruby_yaml_without_filemask(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "locale").mkdir()
            (tmppath / "locale/en.yml").write_text("en:\n  hello: world\n")
            discovery = YAMLDiscovery(Finder(tmppath))
            result: ResultDict = {"template": "locale/en.yml"}

            discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "ruby-yaml")

    def test_non_matching_single_key_yaml_without_filemask(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "locale").mkdir()
            (tmppath / "locale/en.yml").write_text("cs:\n  hello: svet\n")
            discovery = YAMLDiscovery(Finder(tmppath))
            result: ResultDict = {"template": "locale/en.yml"}

            discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertNotIn("file_format", result)

    def test_ruby_yaml_with_filemask(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.yml").write_text("en:\n  hello: world\n")
            discovery = YAMLDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "*.yml", "template": "en.yml"}

            discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "ruby-yaml")

    def test_non_string_yaml_key_keeps_format(self) -> None:
        for content in ("1: hello\n", "? [en, cs]\n: hello\n"):
            for with_filemask in (False, True):
                with (
                    self.subTest(content=content, with_filemask=with_filemask),
                    tempfile.TemporaryDirectory() as tmpdir,
                ):
                    tmppath = Path(tmpdir)
                    (tmppath / "en.yml").write_text(content)
                    discovery = YAMLDiscovery(Finder(tmppath))
                    result: ResultDict = {
                        "template": "en.yml",
                        "file_format": "yaml",
                    }
                    if with_filemask:
                        result["filemask"] = "*.yml"
                    expected = result.copy()

                    discovery.adjust_format(self.get_candidate(discovery, result))

                    self.assertEqual(result, expected)

    def test_numeric_yaml_key_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.yml").write_text("1: hello\n")
            (tmppath / "cs.yml").write_text("1: ahoj\n")
            discovery = YAMLDiscovery(Finder(tmppath))

            self.assert_discovery(
                discovery.discover(),
                [{"filemask": "*.yml", "file_format": "yaml", "template": "en.yml"}],
            )

    def test_ruby_yaml_header_variants(self) -> None:
        for key, marker in product(
            ("en", "'en'", '"en"'), ("---", "--- # translations")
        ):
            content = f"%YAML 1.2\n{marker}\n# comment\n{key}: # locale\n  hello: world\n...\n"
            with (
                self.subTest(key=key, marker=marker),
                tempfile.TemporaryDirectory() as tmpdir,
            ):
                tmppath = Path(tmpdir)
                (tmppath / "en.yml").write_text(content)
                discovery = YAMLDiscovery(Finder(tmppath))
                result: ResultDict = {"filemask": "*.yml", "template": "en.yml"}

                discovery.adjust_format(self.get_candidate(discovery, result))

            self.assertEqual(result["file_format"], "ruby-yaml")

    def test_ruby_yaml_inline_root_values(self) -> None:
        for value in ("{}", "{hello: world}", "&base"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmpdir:
                tmppath = Path(tmpdir)
                (tmppath / "en.yml").write_text(f"en: {value}\n")
                discovery = YAMLDiscovery(Finder(tmppath))
                result: ResultDict = {"filemask": "*.yml", "template": "en.yml"}

                discovery.adjust_format(self.get_candidate(discovery, result))

            self.assertEqual(result["file_format"], "ruby-yaml")

    def test_yaml_content_after_document_end_keeps_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.yml").write_text("en:\n  hello: world\n...\ncs:\n")
            discovery = YAMLDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.yml",
                "file_format": "yaml",
                "template": "en.yml",
            }

            discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "yaml")

    def test_additional_root_key_keeps_format(self) -> None:
        self.assertIsNone(
            files_module._get_ruby_yaml_root_key("en:\n  hello: world\ncs:\n")
        )

    def test_ruby_yaml_line_limit(self) -> None:
        with patch.object(files_module, "YAML_SCAN_MAX_LINES", 3):
            for separator in ("\n", "\r\n", "\r", "\u2028"):
                with self.subTest(separator=separator):
                    for lines in (
                        ("en:", "  hello: world"),
                        ("en:", "", "  hello: world"),
                        ("en:", "# comment", "  hello: world"),
                    ):
                        content = separator.join(lines) + separator
                        self.assertEqual(
                            files_module._get_ruby_yaml_root_key(content), "en"
                        )
                        if len(lines) == files_module.YAML_SCAN_MAX_LINES:
                            self.assertIsNone(
                                files_module._get_ruby_yaml_root_key(
                                    content + "  another: value"
                                )
                            )

    def test_ruby_yaml_line_limit_keeps_plain_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.yml").write_text("en:\n# comment\n  a: b\n  c: d\n")
            (tmppath / "cs.yml").write_text("cs:\n  a: b\n")

            with patch.object(files_module, "YAML_SCAN_MAX_LINES", 3):
                results = api_module.discover(tmppath)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["file_format"], "yaml")
        self.assertFalse(results.truncated)
        self.assertFalse(results.limit_reasons)

    def test_multi_key_yaml_keeps_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.yml").write_text("en: hello\ncs: ahoj\n")
            (tmppath / "cs.yml").write_text("en: hello\ncs: ahoj\n")

            discovery = YAMLDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [{"filemask": "*.yml", "file_format": "yaml", "template": "en.yml"}],
            )

    def test_deep_yaml_detects_ruby_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            lines = ["en:"]
            lines.extend(f"{'  ' * (depth + 1)}level_{depth}:" for depth in range(1000))
            lines.append(f"{'  ' * 1001}leaf: value")
            (tmppath / "en.yml").write_text("\n".join(lines))

            discovery = YAMLDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.yml",
                "file_format": "yaml",
                "template": "en.yml",
            }
            discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "ruby-yaml")

    def test_flow_nesting_payload_detects_root_without_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.yml").write_text("en: " + "[" * 1000 + "]" * 1000)
            discovery = YAMLDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.yml",
                "file_format": "yaml",
                "template": "en.yml",
            }

            discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "ruby-yaml")


class TOMLDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = TOMLDiscovery(
            self.get_finder(
                [
                    "translations/en/messages.en.toml",
                    "translations/de/messages.de.toml",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "translations/*/messages.*.toml",
                    "file_format": "toml",
                    "template": "translations/en/messages.en.toml",
                },
            ],
        )

    def test_no_template_adjust_format(self) -> None:
        discovery = TOMLDiscovery(self.get_finder([]))
        result: ResultDict = {"filemask": "translations/*.toml"}
        discovery.adjust_format(self.get_candidate(discovery, result))
        self.assertEqual(result, {"filemask": "translations/*.toml"})

    def test_malformed_toml_keeps_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.toml").write_text("[broken\n")
            (tmppath / "cs.toml").write_text("[broken\n")

            discovery = TOMLDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "*.toml",
                        "file_format": "toml",
                        "template": "en.toml",
                    },
                ],
            )

    def test_multiline_string_does_not_trigger_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.toml").write_text(
                "text = '''\n[[messages]]\nid = \"fake\"\n'''\n",
                encoding="utf-8",
            )
            discovery = TOMLDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.toml",
                "file_format": "toml",
                "template": "en.toml",
            }

            discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(
            result,
            {
                "filemask": "*.toml",
                "file_format": "toml",
                "template": "en.toml",
            },
        )

    def test_escaped_multiline_delimiter_does_not_hide_messages(self) -> None:
        self.assertTrue(
            files_module._is_go_i18n_toml(
                'text = """\nescaped \\""" still text\n"""\n'
                '[[messages]]\nid = "hello"\n'
            )
        )

    def test_toml_lexical_detection(self) -> None:
        self.assertTrue(
            files_module._is_go_i18n_toml(
                'title = "escaped \\" quote" # comment\n'
                "[[messages]] # comment\n"
                'description = "Greeting"\n'
                'id = "hello"\n'
            )
        )
        self.assertFalse(
            files_module._is_go_i18n_toml(
                '[[messages]]\n[[messages.metadata]]\nid = "not-first-message"\n'
            )
        )

    def test_toml_quoted_keys(self) -> None:
        for quote in ("'", '"'):
            with self.subTest(quote=quote):
                self.assertTrue(
                    files_module._is_go_i18n_toml(
                        f"[[{quote}messages{quote}]]\n"
                        f"{quote}id{quote} = {quote}hello{quote}\n"
                    )
                )

    def test_toml_inline_messages(self) -> None:
        for content in (
            'messages = [{ id = "hello" }]\n',
            "'messages' = [\n  { description = 'Greeting',\n    'id' = 'hello' }\n]\n",
        ):
            with self.subTest(content=content):
                self.assertTrue(files_module._is_go_i18n_toml(content))

        for content in (
            'messages = [{ metadata = { id = "nested" } }]\n',
            "messages = [\n  { description = 'No identifier' }\n]\n",
            'messages = ["metadata", { id = "not-first" }]\n',
            "messages = [{ ]\n",
        ):
            with self.subTest(content=content):
                self.assertFalse(files_module._is_go_i18n_toml(content))

    def test_long_toml_values(self) -> None:
        long_value = "x" * (1024 * 1024 - 100)

        self.assertTrue(
            files_module._is_go_i18n_toml(
                f'title = "{long_value}"\n[[messages]]\nid = "hello"\n'
            )
        )
        self.assertTrue(
            files_module._is_go_i18n_toml(
                f'messages = [{{ description = "{long_value}", id = "hello" }}]\n'
            )
        )

    def test_toml_lexical_budget(self) -> None:
        content = 'title = "messages id"\n[[messages]]\nid = "hello"\n'
        self.assertTrue(files_module._is_go_i18n_toml(content))

        with patch.object(files_module, "TOML_SCAN_MAX_TOKENS", 1):
            self.assertFalse(files_module._is_go_i18n_toml(content))

    def test_toml_shared_budget(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(files_module, "TOML_SCAN_MAX_TOKENS", 2),
            patch.object(files_module, "TOML_SCAN_TOTAL_MAX_TOKENS", 4),
        ):
            root = Path(tmpdir)
            for name in ("a", "b", "c"):
                directory = root / name
                directory.mkdir()
                prefix = "\n" if name == "a" else ""
                (directory / "en.toml").write_text(prefix + "[[messages]]\nid = 1\n")
                (directory / "cs.toml").touch()
            (root / "cs.po").touch()
            finder = Finder(root)
            discovery = TOMLDiscovery(finder)
            for eager in (False, True):
                with patch.object(finder, "open", wraps=finder.open) as opened:
                    self.assertEqual(
                        [r["file_format"] for r in discovery.discover(eager=eager)],
                        ["toml", "go-i18n-toml", "toml"],
                    )
                    self.assertEqual(opened.call_count, 2)
            results = api_module.discover(
                root, limits=api_module.DiscoveryLimits.unlimited()
            )
            self.assertFalse(results.truncated)
            self.assertEqual(
                sum(r["file_format"] == "go-i18n-toml" for r in results), 1
            )
            self.assertTrue(any(r["file_format"] == "po" for r in results))

    def test_toml_special_free_lines_use_budget(self) -> None:
        content = "messages\nid\n" + "a\n" * (1024 * 1024 // 2)

        with patch.object(
            files_module, "_toml_line_code", wraps=files_module._toml_line_code
        ) as scan_line:
            self.assertFalse(files_module._is_go_i18n_toml(content))

        self.assertEqual(scan_line.call_count, files_module.TOML_SCAN_MAX_TOKENS)

    def test_toml_scanner_termination(self) -> None:
        self.assertFalse(
            files_module._is_go_i18n_toml(
                '[other]\nmessages = [{ id = "not-at-root" }]\n'
            )
        )

        stack = ["[", "{"]
        self.assertEqual(
            files_module._scan_toml_inline_message(
                "]", stack, expects_key=False, budget=files_module._TomlScanBudget()
            ),
            (False, False),
        )
        self.assertEqual(stack, [])
        self.assertEqual(
            files_module._scan_toml_inline_message(
                "description = value",
                ["[", "{"],
                expects_key=True,
                budget=files_module._TomlScanBudget(),
            ),
            (False, False),
        )

    def test_long_toml_lines_runtime(self) -> None:
        padding = "x" * (1024 * 1024 - 30)
        contents = (
            f'"{padding}"',
            f'"messages id {padding}"',
            f"messages id {padding}",
            '"messages id ' + '\\"' * (512 * 1024 - 10) + '"',
            "messages = [{" + "," * (1024 * 1024 - 30) + 'id = "x"}]',
        )

        start = monotonic()
        for content in contents:
            self.assertFalse(files_module._is_go_i18n_toml(content))
        duration = monotonic() - start

        # Leave headroom for slower or contended CI workers while still catching
        # the unbounded lexical scanning this test guards against.
        self.assertLess(duration, 0.2)

    def test_deeply_nested_toml_does_not_trigger_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            content = "[a]\nb = " + "[" * 5000 + "]" * 5000 + "\n"
            (tmppath / "en.toml").write_text(content, encoding="utf-8")
            (tmppath / "cs.toml").write_text(content, encoding="utf-8")
            discovery = TOMLDiscovery(Finder(tmppath))

            results = list(discovery.discover())

        self.assert_discovery(
            results,
            [
                {
                    "filemask": "*.toml",
                    "file_format": "toml",
                    "template": "en.toml",
                },
            ],
        )

    def test_deep_table_many_keys_toml_runtime(self) -> None:
        depth = 998
        content = (
            "["
            + ".".join(f"h{index}" for index in range(depth))
            + "]\n"
            + "".join(f"k{index}=1\n" for index in range(10_000))
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.toml").write_text(content, encoding="utf-8")
            discovery = TOMLDiscovery(Finder(tmppath))

            start = monotonic()
            results = list(discovery.discover())
            duration = monotonic() - start

        self.assertEqual(results[0]["file_format"], "toml")
        self.assertLess(duration, 1)


class ARBDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = ARBDiscovery(
            self.get_finder(
                [
                    "lib/l10n/intl_en.arb",
                    "lib/l10n/intl_messages.arb",
                    "lib/l10n/intl_cs.arb",
                    "res/values/strings_en.arb",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "lib/l10n/intl_*.arb",
                    "file_format": "arb",
                    "template": "lib/l10n/intl_en.arb",
                    "intermediate": "lib/l10n/intl_messages.arb",
                },
                {
                    "filemask": "res/values/strings_*.arb",
                    "file_format": "arb",
                    "template": "res/values/strings_en.arb",
                },
            ],
        )

    def test_existing_intermediate_is_kept(self) -> None:
        discovery = ARBDiscovery(
            self.get_finder(["lib/l10n/intl_messages.arb"]),
        )
        result: ResultDict = {
            "filemask": "lib/l10n/intl_*.arb",
            "intermediate": "existing.arb",
        }
        discovery.fill_in_new_base(result)
        self.assertEqual(result["intermediate"], "existing.arb")


class HTMLDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = HTMLDiscovery(self.get_finder(["docs/en.html", "docs/cs.html"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "docs/*.html",
                    "file_format": "html",
                    "template": "docs/en.html",
                    "new_base": "docs/en.html",
                },
            ],
        )

    def test_template_required(self) -> None:
        discovery = HTMLDiscovery(
            self.get_finder(
                [
                    "django/forms/widgets/input.html",
                    "django/forms/widgets/cy.html",
                ],
            ),
        )
        self.assert_discovery(discovery.discover(), [])


class CSVDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = CSVDiscovery(self.get_finder(["csv/en.csv", "csv/cs.csv"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "csv/*.csv",
                    "file_format": "csv",
                    "new_base": "csv/en.csv",
                },
                {
                    "filemask": "csv/*.csv",
                    "file_format": "csv",
                    "template": "csv/en.csv",
                    "new_base": "csv/en.csv",
                },
            ],
        )

    def test_without_template(self) -> None:
        discovery = CSVDiscovery(self.get_finder(["csv/cs.csv"]))
        self.assert_discovery(
            discovery.discover(),
            [{"filemask": "csv/*.csv", "file_format": "csv"}],
        )

    def test_simple_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "csv").mkdir()
            (tmppath / "csv/en.csv").write_text('"key";"Source string"\n')
            (tmppath / "csv/cs.csv").write_text('"key";"Target string"\n')

            discovery = CSVDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "csv/*.csv",
                        "file_format": "csv-simple",
                        "new_base": "csv/en.csv",
                    },
                    {
                        "filemask": "csv/*.csv",
                        "file_format": "csv-simple",
                        "template": "csv/en.csv",
                        "new_base": "csv/en.csv",
                    },
                ],
            )

    def test_multi_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "csv").mkdir()
            (tmppath / "csv/en.csv").write_text(
                '"context","source"\n'
                '"22298006","Myocardial infarction"\n'
                '"271681002","Stomach ache"\n',
            )
            (tmppath / "csv/fr.csv").write_text(
                '"context","source","target"\n'
                '"22298006","Myocardial infarction","Infarction"\n'
                '"22298006","Myocardial infarction","Heart attack"\n'
                '"271681002","Stomach ache","Stomach pain"\n',
            )

            discovery = CSVDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "csv/*.csv",
                        "file_format": "csv-multi",
                        "new_base": "csv/en.csv",
                    },
                    {
                        "filemask": "csv/*.csv",
                        "file_format": "csv-multi",
                        "template": "csv/en.csv",
                        "new_base": "csv/en.csv",
                    },
                ],
            )


class CSVHelperTest(DiscoveryTestCase):
    @staticmethod
    def _read_rows(content: str) -> list[list[str]] | None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "sample.csv").write_text(content)
            finder = Finder(tmppath)
            path = next(finder.mask_matches("sample.csv"))
            return files_module._read_csv_rows(finder, path)

    def test_decode_content_fallbacks(self) -> None:
        self.assertEqual(
            files_module._decode_content("Pozdrav".encode("utf-16")),
            "Pozdrav",
        )
        self.assertEqual(files_module._decode_content(b"\xff"), "\u00ff")

    def test_read_text_sample_open_error(self) -> None:
        class FailingFinder:
            @staticmethod
            def open(_path: Path, _mode: str = "rb") -> None:
                raise OSError

        sample = files_module._read_text_sample(
            cast("Finder", FailingFinder()),
            Path("missing.csv"),
        )
        self.assertIsNone(sample)
        self.assertIsNone(
            files_module._read_csv_rows(
                cast("Finder", FailingFinder()),
                Path("missing.csv"),
            )
        )

    def test_detect_csv_delimiters(self) -> None:
        for delimiter in files_module.CSV_DELIMITERS:
            with self.subTest(delimiter=delimiter):
                content = f"source{delimiter}target\nHello{delimiter}Ahoj\n"
                self.assertEqual(
                    files_module._detect_csv_dialect(content), (delimiter, '"', False)
                )

        sample = "a,b\n" * (files_module.CSV_SAMPLE_ROWS + 1)
        self.assertEqual(files_module._detect_csv_dialect(sample), (",", '"', False))

    def test_detect_csv_quote_character(self) -> None:
        content = "source,target\n'hello, world','ahoj, svete'\n"
        self.assertEqual(files_module._detect_csv_dialect(content), (",", "'", False))
        self.assertEqual(
            self._read_rows(content),
            [["source", "target"], ["hello, world", "ahoj, svete"]],
        )

    def test_detect_csv_delimiter_does_not_prefer_more_columns(self) -> None:
        content = 'a;a,b,c\na;"a,b,c"\n'
        self.assertEqual(files_module._detect_csv_dialect(content), (";", '"', False))
        self.assertEqual(self._read_rows(content), [["a", "a,b,c"], ["a", "a,b,c"]])

    def test_detect_csv_quote_syntax_before_embedded_delimiter(self) -> None:
        content = "source,target\n" + "'hello','ahoj'\n" * 70
        content += "'hello, world','ahoj, svete'\n"

        self.assertGreater(len(content), files_module.CSV_DIALECT_SNIFF_MAX_CHARS)
        self.assertEqual(
            files_module._detect_csv_dialect(
                content[: files_module.CSV_DIALECT_SNIFF_MAX_CHARS]
            ),
            (",", "'", False),
        )
        self.assertTrue(files_module._is_csv_simple(self._read_rows(content) or []))

    def test_detect_csv_skipinitialspace(self) -> None:
        content = 'source, target\nfoo, "hello, world"\n'
        self.assertEqual(files_module._detect_csv_dialect(content), (",", '"', True))
        self.assertEqual(
            self._read_rows(content),
            [["source", "target"], ["foo", "hello, world"]],
        )

    def test_read_csv_rows_limits_delimiter_sample(self) -> None:
        content = ',"' + "a" * 5 + '",' * 2048
        with patch.object(
            files_module,
            "_detect_csv_dialect",
            wraps=files_module._detect_csv_dialect,
        ) as detect:
            self._read_rows(content)

        detect.assert_called_once()
        sample = detect.call_args.args[0]
        self.assertEqual(sample, content[: files_module.CSV_DIALECT_SNIFF_MAX_CHARS])
        self.assertLessEqual(len(sample), 1024)

    def test_csv_sniffer_backtracking_payload(self) -> None:
        iterations = 100
        content = '"",' * iterations + '"' * iterations + "0" + '"' * iterations + "0"

        start = monotonic()
        self._read_rows(content)
        duration = monotonic() - start

        self.assertLess(duration, 0.1)

    def test_read_csv_rows_skips_empty_rows(self) -> None:
        self.assertEqual(
            self._read_rows("source,target\n,\nHello,Ahoj\n"),
            [["source", "target"], ["Hello", "Ahoj"]],
        )

    def test_read_csv_rows_limit(self) -> None:
        rows = self._read_rows("source,target\n" + "Hello,Ahoj\n" * 100)
        self.assertIsNotNone(rows)
        rows = cast("list[list[str]]", rows)
        self.assertEqual(len(rows), files_module.CSV_SAMPLE_ROWS)

    def test_read_csv_rows_limits_consumed_empty_rows(self) -> None:
        empty_row = ",,,,\n"
        consumed_limit = 10 * files_module.CSV_SAMPLE_ROWS
        self.assertEqual(
            files_module._parse_csv_rows(
                empty_row * consumed_limit + "source,target\n"
            ),
            [],
        )
        self.assertEqual(
            files_module._parse_csv_rows(
                empty_row * (consumed_limit - 1) + "source,target\n"
            ),
            [["source", "target"]],
        )
        self.assertEqual(
            files_module._parse_csv_rows(empty_row * 200_000 + "source,target\n"),
            [],
        )

    def test_read_csv_rows_reader_error(self) -> None:
        with patch.object(files_module.csv, "reader", side_effect=csv.Error):
            self.assertIsNone(self._read_rows("source,target\nHello,Ahoj\n"))

    def test_csv_header_empty_rows(self) -> None:
        self.assertEqual(files_module._csv_header([]), [])

    def test_csv_multi_requires_context(self) -> None:
        self.assertFalse(files_module._is_csv_multi([["source", "target"]]))

    def test_csv_multi_uses_target_without_source(self) -> None:
        self.assertTrue(
            files_module._is_csv_multi(
                [
                    ["context", "target"],
                    ["menu.file", "File"],
                    ["menu.file", "Document"],
                ],
            ),
        )

    def test_csv_multi_requires_source_or_target(self) -> None:
        self.assertFalse(files_module._is_csv_multi([["context"]]))

    def test_csv_multi_skips_short_rows(self) -> None:
        self.assertFalse(
            files_module._is_csv_multi(
                [
                    ["context", "source"],
                    ["menu.file"],
                    ["menu.edit", "Edit"],
                ],
            ),
        )

    def test_csv_simple_rejects_non_two_column_rows(self) -> None:
        self.assertFalse(files_module._is_csv_simple([["source", "target", "extra"]]))


class FormatSniffLimitTest(DiscoveryTestCase):
    def test_text_sample_uses_shared_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "sample.txt").write_text("abcdef", encoding="utf-8")
            finder = Finder(tmppath)
            path = next(finder.mask_matches("sample.txt"))

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 4):
                self.assertEqual(files_module._read_text_sample(finder, path), "abcd")
                self.assertIsNone(files_module._read_text_sniff_content(finder, path))

    def test_sniff_content_accepts_exact_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "sample.txt").write_text("abcd", encoding="utf-8")
            finder = Finder(tmppath)
            path = next(finder.mask_matches("sample.txt"))

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 4):
                self.assertEqual(
                    files_module._read_binary_sniff_content(finder, path), b"abcd"
                )
                self.assertEqual(
                    files_module._read_text_sniff_content(finder, path), "abcd"
                )

    def test_binary_sniff_sample_reports_incomplete_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "sample.txt").write_text("abcdef", encoding="utf-8")
            finder = Finder(tmppath)
            path = next(finder.mask_matches("sample.txt"))

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 4):
                self.assertEqual(
                    files_module._read_binary_sniff_sample(finder, path),
                    (b"abcd", False),
                )

    def test_binary_sniff_sample_open_error(self) -> None:
        class FailingFinder:
            @staticmethod
            def open(_path: Path, _mode: str = "rb") -> None:
                raise OSError

        finder = self.get_finder([])

        self.assertIsNone(
            files_module._read_binary_sniff_sample(finder, PurePath("missing.txt"))
        )
        self.assertIsNone(
            files_module._read_binary_sniff_sample(
                cast("Finder", FailingFinder()),
                Path("missing.txt"),
            )
        )
        self.assertIsNone(
            files_module._read_binary_sniff_content(
                cast("Finder", FailingFinder()),
                Path("missing.txt"),
            )
        )


class AggregateFormatSniffLimitTest(DiscoveryTestCase):
    def test_direct_discovery_shares_sniff_byte_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for index in range(3):
                (root / f"messages{index}_cs.properties").write_bytes(b"a=xy")
            discovery = JavaDiscovery(Finder(root))
            original_open = Finder.open
            opened: list[PurePath] = []

            def tracked_open(finder: Finder, path: PurePath, mode: str = "r") -> object:
                self.assertEqual(mode, "rb")
                opened.append(path)
                return original_open(finder, path, "rb")

            with (
                patch.object(base_module, "DISCOVERY_SNIFF_MAX_BYTES", 8),
                patch.object(Finder, "open", tracked_open),
            ):
                self.assertEqual(len(list(discovery.discover())), 3)
                self.assertIsNone(discovery._run_sniff_budget)
                self.assertEqual(len(list(discovery.discover())), 3)

        self.assertEqual(len(opened), 4)
        self.assertEqual(opened[0], opened[1])
        self.assertEqual(opened[2], opened[3])

    def test_direct_discovery_shares_sniff_file_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for index in range(2):
                (root / f"messages{index}_cs.properties").write_bytes(b"a=xy")
            discovery = JavaDiscovery(Finder(root))
            discovery._set_run_discovery_budget(base_module.DiscoveryBudget())
            with (
                patch.object(base_module, "DISCOVERY_SNIFF_MAX_FILES", 1),
                patch.object(Finder, "open", wraps=discovery.finder.open) as opened,
            ):
                self.assertEqual(len(list(discovery.discover())), 2)
            self.assertEqual(opened.call_count, 1)
            self.assertIsNone(discovery._run_sniff_budget)

    def test_direct_discovery_preserves_injected_sniff_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "messages_cs.properties").write_bytes(b"a=xy")
            discovery = JavaDiscovery(Finder(root))
            discovery._set_run_discovery_budget(base_module.DiscoveryBudget())
            budget = base_module.SniffBudget(4, 1)
            discovery._set_run_sniff_budget(budget)
            iterator = discovery.discover()
            next(iterator)
            iterator.close()

        self.assertIs(discovery._run_sniff_budget, budget)
        self.assertTrue(budget.exhausted)

    def test_direct_discovery_clears_owned_sniff_budget_on_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "messages_cs.properties").write_bytes(b"a=xy")
            discovery = JavaDiscovery(Finder(root))
            iterator = discovery.discover()
            next(iterator)
            self.assertIsNotNone(discovery._run_sniff_budget)
            iterator.close()
        self.assertIsNone(discovery._run_sniff_budget)

    def test_format_sniff_budget_limits_total_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "first.txt").write_text("abc", encoding="utf-8")
            (tmppath / "second.txt").write_text("def", encoding="utf-8")
            finder = Finder(tmppath)
            paths = iter(finder.mask_matches("*.txt"))

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 4):
                budget = files_module._FormatSniffBudget()
                self.assertEqual(budget.read(finder, next(paths)), (b"abc", True))
                self.assertEqual(budget.read(finder, next(paths)), (b"d", False))
                self.assertIsNone(budget.read(finder, Path("third.txt")))

        self.assertTrue(budget.exhausted)
        self.assertEqual(budget.remaining_bytes, 0)

    def test_format_sniff_budget_counts_read_failures(self) -> None:
        with (
            patch.object(files_module, "FORMAT_SNIFF_MAX_FILES", 2),
            patch.object(files_module, "_read_binary_sniff_sample", return_value=None),
        ):
            budget = files_module._FormatSniffBudget()
            self.assertIsNone(budget.read(self.get_finder([]), Path("first.txt")))
            self.assertIsNone(budget.read(self.get_finder([]), Path("second.txt")))

        self.assertTrue(budget.exhausted)

    def test_csv_format_sniff_limits_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "a.txt").write_text("not csv", encoding="utf-8")
            (tmppath / "b.txt").write_text(
                "source,target\nHello,Ahoj\n", encoding="utf-8"
            )
            discovery = TXTDiscovery(Finder(tmppath))
            result: ResultDict = {"filemask": "*.txt", "file_format": "txt"}

            with (
                patch.object(files_module, "FORMAT_SNIFF_MAX_FILES", 1),
                patch.object(
                    files_module,
                    "_read_binary_sniff_sample",
                    wraps=files_module._read_binary_sniff_sample,
                ) as read,
            ):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "txt")
        self.assertEqual(read.call_count, 1)

    def test_java_format_sniff_limits_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "a.properties").write_text("hello=world\n")
            (tmppath / "b.properties").write_text("# XWiki\nhello=world\n")
            discovery = JavaDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.properties",
                "file_format": "properties",
            }

            with (
                patch.object(discovery, "adjust_encoding"),
                patch.object(files_module, "FORMAT_SNIFF_MAX_FILES", 1),
                patch.object(
                    files_module,
                    "_read_binary_sniff_sample",
                    wraps=files_module._read_binary_sniff_sample,
                ) as read,
            ):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "properties")
        self.assertEqual(read.call_count, 1)

    def test_flat_xml_format_sniff_limits_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "a.xml").write_text("<resources/>")
            (tmppath / "b.xml").write_text(
                "<xwikidoc><syntaxId>plain/1.0</syntaxId></xwikidoc>"
            )
            discovery = FlatXMLDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.xml",
                "file_format": "flatxml",
                "template": "a.xml",
            }

            with (
                patch.object(files_module, "FORMAT_SNIFF_MAX_FILES", 1),
                patch.object(
                    files_module,
                    "_read_binary_sniff_sample",
                    wraps=files_module._read_binary_sniff_sample,
                ) as read,
            ):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "flatxml")
        self.assertEqual(read.call_count, 1)

    def test_template_less_json_reads_each_file_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            for name in ("a.json", "b.json"):
                (tmppath / name).write_text('{"group": {"value": 1}}')
            discovery = JSONDiscovery(Finder(tmppath))

            with patch.object(
                files_module,
                "_read_binary_sniff_sample",
                wraps=files_module._read_binary_sniff_sample,
            ) as read:
                self.assertFalse(
                    discovery.has_template_less_content(
                        self.get_candidate(discovery, {"filemask": "*.json"})
                    )
                )

        self.assertEqual(read.call_count, 2)

    def test_template_less_json_skips_read_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "a.json").write_text("{}")
            discovery = JSONDiscovery(Finder(tmppath))

            with patch.object(
                files_module, "_read_binary_sniff_sample", return_value=None
            ):
                self.assertFalse(
                    discovery.has_template_less_content(
                        self.get_candidate(discovery, {"filemask": "*.json"})
                    )
                )

    def test_template_less_json_keeps_result_when_file_limit_is_reached(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            for name in ("a.json", "b.json"):
                (tmppath / name).write_text('{"group": {"value": 1}}')
            discovery = JSONDiscovery(Finder(tmppath))

            with patch.object(files_module, "FORMAT_SNIFF_MAX_FILES", 1):
                self.assertTrue(
                    discovery.has_template_less_content(
                        self.get_candidate(discovery, {"filemask": "*.json"})
                    )
                )

    def test_template_less_json_uses_confirmed_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for index in range(3):
                path = root / "en" / f"x{index}-en" / "messages.json"
                path.parent.mkdir(parents=True)
                path.write_text("[]\n")
            discovery = JSONDiscovery(Finder(root))
            result: ResultDict = {"filemask": "*/x2-*/messages.json"}
            candidate = DiscoveryCandidate(
                result,
                [discovery.finder._files_by_path["en/x2-en/messages.json"]],
            )

            self.assertFalse(discovery.has_template_less_content(candidate))

    def test_template_less_json_drops_conclusively_inspected_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "a.json").write_text('{"group": {"value": 1}}')
            discovery = JSONDiscovery(Finder(tmppath))

            with patch.object(files_module, "FORMAT_SNIFF_MAX_FILES", 1):
                self.assertFalse(
                    discovery.has_template_less_content(
                        self.get_candidate(discovery, {"filemask": "*.json"})
                    )
                )


class GlobalSniffLimitTest(DiscoveryTestCase):
    def test_child_budget_charges_parent(self) -> None:
        parent = base_module.SniffBudget(10, 3)
        child = base_module.SniffBudget(4, 2, parent=parent)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "sample.txt").write_bytes(b"abc")
            finder = Finder(root)
            path = next(finder.mask_matches("sample.txt"))

            self.assertEqual(child.read(finder, path), (b"abc", True))

        self.assertEqual(child.remaining_bytes, 1)
        self.assertEqual(child.remaining_files, 1)
        self.assertEqual(parent.remaining_bytes, 7)
        self.assertEqual(parent.remaining_files, 2)

    def test_read_failure_charges_parent_file_limit(self) -> None:
        parent = base_module.SniffBudget(10, 1)
        child = base_module.SniffBudget(4, 1, parent=parent)

        with patch.object(Finder, "open", side_effect=OSError):
            self.assertIsNone(child.read(self.get_finder([]), Path("missing.txt")))

        self.assertTrue(child.exhausted)
        self.assertTrue(parent.exhausted)
        self.assertEqual(child.remaining_bytes, 4)
        self.assertEqual(parent.remaining_bytes, 10)

        self.assertIsNone(child.read(self.get_finder([]), Path("other.txt")))

    def test_binary_sample_skips_mock_path(self) -> None:
        self.assertIsNone(
            files_module._read_binary_sample(
                self.get_finder(["sample.txt"]),
                PurePath("sample.txt"),
            )
        )

    def test_discover_shares_byte_limit_across_candidates_and_backends(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for index in range(2):
                (root / f"messages{index}_cs.properties").write_bytes(b"xxxx")
            (root / "messages_cs.json").write_text("[]", encoding="utf-8")

            original_open = Finder.open
            opened: list[str] = []

            def tracked_open(finder: Finder, path: PurePath, mode: str = "r") -> object:
                self.assertEqual(mode, "rb")
                opened.append(path.as_posix())
                return original_open(finder, path, "rb")

            with (
                patch.object(Finder, "open", tracked_open),
            ):
                results = api_module.discover(
                    root,
                    limits=api_module.DiscoveryLimits(
                        sniff_max_bytes=8, sniff_max_files=512
                    ),
                )
                self.assertFalse(results.truncated)

        self.assertEqual(opened, ["messages0_cs.properties"] * 2)
        self.assertEqual(
            {result["filemask"] for result in results},
            {
                "messages0_*.properties",
                "messages1_*.properties",
                "messages_*.json",
            },
        )

    def test_discover_shares_file_limit_across_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for index in range(2):
                (root / f"messages{index}_cs.properties").write_bytes(b"xxxx")

            original_open = Finder.open
            opened: list[str] = []

            def tracked_open(finder: Finder, path: PurePath, mode: str = "r") -> object:
                self.assertEqual(mode, "rb")
                opened.append(path.as_posix())
                return original_open(finder, path, "rb")

            with (
                patch.object(Finder, "open", tracked_open),
            ):
                results = api_module.discover(
                    root,
                    limits=api_module.DiscoveryLimits(
                        sniff_max_bytes=1024, sniff_max_files=1
                    ),
                )
                self.assertFalse(results.truncated)

        self.assertEqual(opened, ["messages0_cs.properties"])
        self.assertEqual(len(results), 2)


class FormatSniffContentLimitTest(DiscoveryTestCase):
    def test_sample_decode_fallbacks(self) -> None:
        self.assertEqual(files_module._decode_sample_content(b"\xff"), "\u00ff")
        self.assertEqual(
            files_module._decode_sample_content(b"\xff\xfeA\x00B"),
            "A",
        )
        for encoding in ("utf-32-le", "utf-32-be"):
            with self.subTest(encoding=encoding):
                self.assertEqual(
                    files_module._decode_sample_content("<TS>".encode(encoding)),
                    "<TS>",
                )

    def test_text_sample_ignores_truncated_utf8_character(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "sample.txt").write_text("abc€", encoding="utf-8")
            finder = Finder(tmppath)
            path = next(finder.mask_matches("sample.txt"))

            self.assertEqual(files_module._read_text_sample(finder, path, 4), "abc")

    def test_large_xliff_uses_sample_for_content_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            content = '<xliff version="2.0">' + "x" * 64
            (tmppath / "en.xliff").write_text(content, encoding="utf-8")
            discovery = XliffDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.xliff",
                "file_format": "xliff",
                "template": "en.xliff",
            }

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "xliff2")
        self.assertEqual(result["file_format_params"]["xliff_placeables"], "plain")

    def test_large_xliff_uses_sample_for_negative_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            content = "<xliff><file><body>" + "x" * 64
            (tmppath / "en.xliff").write_text(content, encoding="utf-8")
            discovery = XliffDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.xliff",
                "file_format": "xliff",
                "template": "en.xliff",
            }

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "xliff")
        self.assertEqual(result["file_format_params"]["xliff_placeables"], "plain")

    def test_xliff_skips_missing_sample(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.xliff").write_text("<xliff></xliff>", encoding="utf-8")
            discovery = XliffDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.xliff",
                "file_format": "xliff",
                "template": "en.xliff",
            }

            with patch.object(
                files_module, "_read_binary_sniff_sample", return_value=None
            ):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "xliff")

    def test_large_json_template_skips_content_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            content = json.dumps(
                {"hash": "sha1-abc", "message": "Hello", "padding": "x" * 64}
            )
            (tmppath / "en.json").write_text(content, encoding="utf-8")
            discovery = JSONDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.json",
                "file_format": "json-nested",
                "template": "en.json",
            }

            with (
                patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32),
                patch.object(
                    files_module.json,
                    "loads",
                    side_effect=AssertionError("parser should not run"),
                ),
            ):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "json-nested")

    def test_large_json_read_json_data_skips_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            content = json.dumps({"Hello": "Ahoj", "padding": "x" * 64})
            (tmppath / "bi-cs.json").write_text(content, encoding="utf-8")
            discovery = JSONDiscovery(Finder(tmppath))

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32):
                self.assertIsNone(discovery.read_json_data(Path("bi-cs.json")))

    def test_large_template_less_json_keeps_generic_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            content = json.dumps({"Hello": "Ahoj", "padding": "x" * 64})
            (tmppath / "bi-cs.json").write_text(content, encoding="utf-8")
            discovery = JSONDiscovery(Finder(tmppath))

            with (
                patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32),
                patch.object(
                    files_module.json,
                    "loads",
                    side_effect=AssertionError("parser should not run"),
                ),
            ):
                results = list(discovery.discover())

        self.assert_discovery(
            results,
            [{"filemask": "bi-*.json", "file_format": "json-nested"}],
        )

    def test_large_yaml_skips_content_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.yml").write_text(
                "en:\n  hello: world\n" + "# padding\n" * 8,
                encoding="utf-8",
            )
            discovery = YAMLDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.yml",
                "file_format": "yaml",
                "template": "en.yml",
            }

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "yaml")

    def test_large_php_skips_content_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.php").write_text(
                "<?php\nreturn [\n    'items' => 'one|many',\n];\n"
                + "// padding\n" * 8,
                encoding="utf-8",
            )
            discovery = PHPDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.php",
                "file_format": "php",
                "template": "en.php",
            }

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "php")

    def test_large_php_uses_sample_for_content_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.php").write_text(
                "<?php return ['items' => 'one|many'];\n" + "// padding\n" * 8,
                encoding="utf-8",
            )
            discovery = PHPDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.php",
                "file_format": "php",
                "template": "en.php",
            }

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 40):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "laravel")

    def test_large_android_uses_sample_for_content_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "app/src/res/main/values").mkdir(parents=True)
            (tmppath / "app/src/res/main/values/strings.xml").write_text(
                '<resources><plural name="items"></plural></resources>'
                + "<!-- padding -->" * 8,
                encoding="utf-8",
            )
            discovery = AndroidDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "app/src/res/main/values-*/strings.xml",
                "file_format": "aresource",
                "template": "app/src/res/main/values/strings.xml",
            }

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "moko-resource")

    def test_large_toml_skips_content_refinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "en.toml").write_text(
                '[[messages]]\nid = "hello"\ntranslation = "Hello"\n'
                + "# padding\n" * 8,
                encoding="utf-8",
            )
            discovery = TOMLDiscovery(Finder(tmppath))
            result: ResultDict = {
                "filemask": "*.toml",
                "file_format": "toml",
                "template": "en.toml",
            }

            with patch.object(files_module, "FORMAT_SNIFF_MAX_BYTES", 32):
                discovery.adjust_format(self.get_candidate(discovery, result))

        self.assertEqual(result["file_format"], "toml")


class PHPDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = PHPDiscovery(self.get_finder(["test/en.php"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "test/*.php",
                    "file_format": "php",
                    "template": "test/en.php",
                    "new_base": "test/en.php",
                },
            ],
        )

    def test_no_template_adjust_format(self) -> None:
        discovery = PHPDiscovery(self.get_finder([]))
        result: ResultDict = {"filemask": "test/*.php"}
        discovery.adjust_format(self.get_candidate(discovery, result))
        self.assertEqual(result, {"filemask": "test/*.php"})

    def test_laravel_plural_detection(self) -> None:
        tests = (
            (b"'apples' => 'one|many'", True),
            (b"'key|context' => 'value'", False),
            (b"'key' => 'value'\n'one|many'", False),
            (b"'key' =>\n'one|many'", False),
        )

        for content, expected in tests:
            with self.subTest(content=content):
                self.assertEqual(
                    files_module.LARAVEL_BYTES_RE.search(content) is not None,
                    expected,
                )

    def test_laravel_plural_detection_runtime(self) -> None:
        content = b"return [" + b"=>" * 64_000

        start = monotonic()
        match = files_module.LARAVEL_BYTES_RE.search(content)
        duration = monotonic() - start

        self.assertIsNone(match)
        self.assertLess(duration, 0.1)


class RCDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = RCDiscovery(self.get_finder(["test_enu.rc", "other_ENU.rc"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "test_*.rc",
                    "file_format": "rc",
                    "template": "test_enu.rc",
                    "new_base": "test_enu.rc",
                },
                {
                    "filemask": "other_*.rc",
                    "file_format": "rc",
                    "template": "other_ENU.rc",
                    "new_base": "other_ENU.rc",
                },
            ],
        )

    def test_non_english_aliases(self) -> None:
        discovery = RCDiscovery(self.get_finder([]))
        self.assertEqual(discovery.get_language_aliases("cs"), ["cs"])


class TXTDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = TXTDiscovery(
            self.get_finder(
                [
                    "foo/en.txt",
                    "bar/cs.txt",
                    "baz/other.txt",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "bar/*.txt",
                    "file_format": "txt",
                },
                {
                    "filemask": "foo/*.txt",
                    "template": "foo/en.txt",
                    "new_base": "foo/en.txt",
                    "file_format": "txt",
                },
            ],
        )

    def test_simple_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "docs").mkdir()
            (tmppath / "docs/en.txt").write_text('"key";"Source string"\n')
            (tmppath / "docs/cs.txt").write_text('"key";"Target string"\n')

            discovery = TXTDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "docs/*.txt",
                        "file_format": "csv-simple",
                        "template": "docs/en.txt",
                        "new_base": "docs/en.txt",
                    },
                ],
            )

    def test_hint(self) -> None:
        discovery = TXTDiscovery(
            self.get_finder(
                [
                    "baz/other.txt",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(hint="baz/*.txt"),
            [
                {
                    "filemask": "baz/*.txt",
                    "file_format": "txt",
                },
            ],
        )


class ConvertedDocumentDiscoveryTest(DiscoveryTestCase):
    def test_idms(self) -> None:
        discovery = IDMLDiscovery(self.get_finder(["docs/en.idms", "docs/cs.idms"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "docs/*.idms",
                    "file_format": "idml",
                    "template": "docs/en.idms",
                    "new_base": "docs/en.idms",
                },
            ],
        )

    def test_xlsx(self) -> None:
        discovery = XLSXDiscovery(self.get_finder(["csv/en.xlsx", "csv/cs.xlsx"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "csv/*.xlsx",
                    "file_format": "xlsx",
                    "new_base": "csv/en.xlsx",
                },
                {
                    "filemask": "csv/*.xlsx",
                    "file_format": "xlsx",
                    "template": "csv/en.xlsx",
                    "new_base": "csv/en.xlsx",
                },
            ],
        )

    def test_mdx(self) -> None:
        discovery = MDXDiscovery(self.get_finder(["docs/en.mdx", "docs/cs.mdx"]))
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "docs/*.mdx",
                    "file_format": "mdx",
                    "template": "docs/en.mdx",
                    "new_base": "docs/en.mdx",
                },
            ],
        )

    def test_wiki_and_asciidoc(self) -> None:
        checks = (
            (DokuWikiDiscovery, "docs/*.dw", "docs/en.dw", "dokuwiki"),
            (MediaWikiDiscovery, "docs/*.mw", "docs/en.mw", "mediawiki"),
            (AsciiDocDiscovery, "docs/*.adoc", "docs/en.adoc", "asciidoc"),
            (WXLDiscovery, "docs/*.wxl", "docs/en.wxl", "wxl"),
        )
        for discovery_class, filemask, template, file_format in checks:
            with self.subTest(file_format=file_format):
                translated = template.replace("en.", "cs.")
                discovery = discovery_class(self.get_finder([template, translated]))
                self.assert_discovery(
                    discovery.discover(),
                    [
                        {
                            "filemask": filemask,
                            "file_format": file_format,
                            "template": template,
                            "new_base": template,
                        },
                    ],
                )


class FormatJSDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = FormatJSDiscovery(
            self.get_finder(
                [
                    "src/lang/cs.json",
                    "src/extracted/en.json",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "src/lang/*.json",
                    "template": "src/extracted/en.json",
                    "file_format": "formatjs",
                },
            ],
        )

    def test_nontranslated(self) -> None:
        discovery = FormatJSDiscovery(
            self.get_finder(
                [
                    "src/extracted/en.json",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "src/lang/*.json",
                    "template": "src/extracted/en.json",
                    "file_format": "formatjs",
                },
            ],
        )


class DTDDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = DTDDiscovery(
            self.get_finder(
                [
                    "locale/cs.dtd",
                    "locale/en.dtd",
                    "locale/de.dtd",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "locale/*.dtd",
                    "template": "locale/en.dtd",
                    "file_format": "dtd",
                },
            ],
        )


class CatkeysDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = CatkeysDiscovery(
            self.get_finder(
                [
                    "locales/cs.catkeys",
                    "locales/en.catkeys",
                    "locales/de.catkeys",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "locales/*.catkeys",
                    "template": "locales/en.catkeys",
                    "file_format": "catkeys",
                },
            ],
        )


class FlatXMLDiscoveryTest(DiscoveryTestCase):
    def test_xwiki_source_only_translation_documents(self) -> None:
        source = """<xwikidoc locale="">
  <object><className>XWiki.TranslationDocumentClass</className></object>
</xwikidoc>"""
        localized = source.replace('locale=""', 'locale="cs"')
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for name, content in (
                ("OnlyTranslations.xml", source),
                ("ExistingTranslations.xml", source),
                ("ExistingTranslations.cs.xml", localized),
                ("LocalizedTranslations.xml", localized),
                ("MalformedTranslations.xml", source.removesuffix("</xwikidoc>")),
                ("OtherTranslations.xml", source.replace("xwikidoc", "resources")),
                (
                    "CommentTranslations.xml",
                    '<xwikidoc locale=""><!-- ' + source + " --></xwikidoc>",
                ),
            ):
                (root / name).write_text(content, encoding="utf-8")
            (root / "MultibyteTranslations.XML").write_text(source, encoding="utf-16")
            self.assert_discovery(
                FlatXMLDiscovery(Finder(root)).discover(),
                [
                    {
                        "filemask": f"{stem}.*.{extension}",
                        "file_format": "xwiki-page-properties",
                        "template": f"{stem}.{extension}",
                        "new_base": f"{stem}.{extension}",
                    }
                    for stem, extension in (
                        ("OnlyTranslations", "xml"),
                        ("ExistingTranslations", "xml"),
                        ("MultibyteTranslations", "XML"),
                    )
                ],
            )

    def test_xwiki_source_only_respects_sniff_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "Translations.xml").touch()
            discovery = FlatXMLDiscovery(Finder(root))
            discovery._set_run_sniff_budget(base_module.SniffBudget(0, 0))
            with patch.object(Finder, "open", side_effect=AssertionError):
                self.assert_discovery(discovery.discover(), [])

    def test_basic(self) -> None:
        discovery = FlatXMLDiscovery(
            self.get_finder(
                [
                    "strings/cs.xml",
                    "strings/en.xml",
                    "strings/de.xml",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "strings/*.xml",
                    "template": "strings/en.xml",
                    "new_base": "strings/en.xml",
                    "file_format": "flatxml",
                },
            ],
        )

    def test_template_required(self) -> None:
        discovery = FlatXMLDiscovery(
            self.get_finder(["tests/fixtures/cy_natural_2.xml"]),
        )
        self.assert_discovery(discovery.discover(), [])

    def test_xwiki_page_properties(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "xml").mkdir()
            content = """<?xml version="1.1" encoding="UTF-8"?>
<xwikidoc version="1.3" reference="XWiki.AdminTranslations" locale="">
  <syntaxId>plain/1.0</syntaxId>
  <content>key=Value</content>
  <object><className>XWiki.TranslationDocumentClass</className></object>
</xwikidoc>
"""
            (tmppath / "xml/XWikiSource.en.xml").write_text(content)
            (tmppath / "xml/XWikiSource.cs.xml").write_text(content)

            discovery = FlatXMLDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "xml/XWikiSource.*.xml",
                        "file_format": "xwiki-page-properties",
                        "template": "xml/XWikiSource.en.xml",
                        "new_base": "xml/XWikiSource.en.xml",
                    },
                ],
            )

    def test_xwiki_fullpage(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "xml").mkdir()
            content = """<?xml version="1.1" encoding="UTF-8"?>
<xwikidoc version="1.3" reference="Sandbox.WebHome" locale="">
  <syntaxId>xwiki/2.1</syntaxId>
  <content>= Sandbox =</content>
</xwikidoc>
"""
            (tmppath / "xml/XWikiFullPage.en.xml").write_text(content)
            (tmppath / "xml/XWikiFullPage.cs.xml").write_text(content)

            discovery = FlatXMLDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "xml/XWikiFullPage.*.xml",
                        "file_format": "xwiki-fullpage",
                        "template": "xml/XWikiFullPage.en.xml",
                        "new_base": "xml/XWikiFullPage.en.xml",
                    },
                ],
            )


class CMPDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = CMPDiscovery(
            self.get_finder(
                [
                    "common/src/commonMain/composeResources/values/strings.xml",
                    "common/src/commonMain/composeResources/values-cs/strings.xml",
                    "common/src/commonMain/composeResources/values-de/strings.xml",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "common/src/commonMain/composeResources/values-*/strings.xml",
                    "template": "common/src/commonMain/composeResources/values/strings.xml",
                    "file_format": "cmp-resource",
                },
            ],
        )


class Mi18nDiscoveryTest(DiscoveryTestCase):
    def test_basic(self) -> None:
        discovery = Mi18nDiscovery(
            self.get_finder(
                [
                    "locales/cs.lang",
                    "locales/en.lang",
                    "locales/de.lang",
                ],
            ),
        )
        self.assert_discovery(
            discovery.discover(),
            [
                {
                    "filemask": "locales/*.lang",
                    "template": "locales/en.lang",
                    "file_format": "mi18n-lang",
                },
            ],
        )


class JSONFormatVariantsTest(DiscoveryTestCase):
    def test_go_i18n_v2(self) -> None:
        """Test go-i18n-json-v2 format detection."""
        finder = self.get_real_finder()
        discovery = JSONDiscovery(finder)
        results = list(discovery.discover())

        # Find the go-i18n-v2 result
        go_v2_results = [
            r for r in results if "go-i18n-v2-en.json" in r.get("template", "")
        ]
        self.assertTrue(len(go_v2_results) > 0, "Should detect go-i18n-v2 format")
        self.assertEqual(go_v2_results[0]["file_format"], "go-i18n-json-v2")

    def test_go_i18n_v2_content_detection(self) -> None:
        """Test go-i18n-json-v2 format content-based detection."""
        # Test with hash and message
        test_json_message = {
            "hash": "sha1-abc123",
            "message": "Hello world",
        }
        # Test with hash and plurals
        test_json_plurals = {
            "hash": "sha1-def456",
            "one": "One item",
            "other": "{{.count}} items",
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            # Create test files
            (tmppath / "message-en.json").write_text(json.dumps(test_json_message))
            (tmppath / "message-cs.json").write_text(json.dumps(test_json_message))
            (tmppath / "plurals-en.json").write_text(json.dumps(test_json_plurals))
            (tmppath / "plurals-cs.json").write_text(json.dumps(test_json_plurals))

            finder = Finder(tmppath)
            discovery = JSONDiscovery(finder)
            results = list(discovery.discover())

            # Should detect as go-i18n-json-v2 based on content
            go_v2_results = [
                r for r in results if r.get("file_format") == "go-i18n-json-v2"
            ]
            self.assertGreater(
                len(go_v2_results),
                0,
                "Should detect go-i18n-json-v2 based on JSON content structure",
            )

    def test_nextcloud_json(self) -> None:
        """Test nextcloud-json format detection."""
        finder = self.get_real_finder()
        discovery = JSONDiscovery(finder)
        results = list(discovery.discover())

        # Find the nextcloud result
        nextcloud_results = [
            r for r in results if "nextcloud-en.json" in r.get("template", "")
        ]
        self.assertTrue(
            len(nextcloud_results) > 0, "Should detect nextcloud-json format"
        )
        self.assertEqual(nextcloud_results[0]["file_format"], "nextcloud-json")

    def test_resjson(self) -> None:
        """Test resjson format detection."""
        finder = self.get_real_finder()
        discovery = JSONDiscovery(finder)
        results = list(discovery.discover())

        # Find the resjson result
        resjson_results = [
            r for r in results if "resjson-en.json" in r.get("template", "")
        ]
        self.assertTrue(len(resjson_results) > 0, "Should detect resjson format")
        self.assertEqual(resjson_results[0]["file_format"], "resjson")


class XLIFFFormatVariantsTest(DiscoveryTestCase):
    def test_apple_xliff(self) -> None:
        """Test XLIFF 1.2 with Apple extensions format detection."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "xliff").mkdir()
            content = """<?xml version="1.0" encoding="UTF-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" version="1.2">
  <file original="Localizable.strings" source-language="en" datatype="plaintext">
    <header><tool tool-id="editor" tool-name="Editor" tool-version="2.0"/></header>
    <body>
      <trans-unit id="items:count:dict">
        <source>NSStringPluralRuleType</source>
      </trans-unit>
    </body>
  </file>
</xliff>
"""
            (tmppath / "xliff/en.xliff").write_text(content)
            (tmppath / "xliff/cs.xliff").write_text(content)

            discovery = XliffDiscovery(Finder(tmppath))
            self.assert_discovery(
                discovery.discover(),
                [
                    {
                        "filemask": "xliff/*.xliff",
                        "file_format": "apple-xliff",
                        "template": "xliff/en.xliff",
                    },
                ],
            )

    def test_xliff2_single_quoted_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir)
            content = (
                "<x:xliff xmlns:x='urn:oasis:names:tc:xliff:document:2.0' "
                "version = '2.1' srcLang='en'></x:xliff>"
            )
            for name in ("en.xlf", "cs.xlf"):
                (path / name).write_text(content, encoding="utf-8")

            results = list(XliffDiscovery(Finder(path)).discover())
            self.assertEqual(results[0]["file_format"], "xliff2")

    def test_xliff2_prefixed_placeables(self) -> None:
        for element, expected in (
            ('<ph id="1"/>', "placeables"),
            ('<x:ph id="1"/>', "placeables"),
            ("<x:phrase/>", "plain"),
            ("<x:pc/>", "placeables"),
            ("<x:sc/>", "placeables"),
            ("<x:ec/>", "placeables"),
            ("<!-- <pc/> --><x:source/>", "plain"),
            ("<x:pc", "plain"),
        ):
            with self.subTest(element=element), tempfile.TemporaryDirectory() as tmpdir:
                path = Path(tmpdir)
                content = (
                    "<x:xliff xmlns:x='urn:oasis:names:tc:xliff:document:2.0' "
                    f"version='2.1' srcLang='en'>{element}</x:xliff>"
                )
                for name in ("en.xlf", "cs.xlf"):
                    (path / name).write_text(content, encoding="utf-8")

                results = list(XliffDiscovery(Finder(path)).discover())
                params = results[0]["file_format_params"]
                self.assertEqual(params["xliff_placeables"], expected)

    def test_xliff2(self) -> None:
        """Test XLIFF 2.0 format detection."""
        finder = self.get_real_finder()
        discovery = XliffDiscovery(finder)
        results = list(discovery.discover())

        # Find the XLIFF 2.0 results
        xliff2_results = [r for r in results if r.get("filemask") == "xliff2/*.xliff"]
        self.assertTrue(len(xliff2_results) > 0, "Should detect XLIFF 2.0 format")
        self.assertEqual(xliff2_results[0]["file_format"], "xliff2")

    def test_xliff2_placeables(self) -> None:
        """Test XLIFF 2.0 with placeables format detection."""
        finder = self.get_real_finder()
        discovery = XliffDiscovery(finder)
        results = list(discovery.discover())

        # Find the XLIFF 2.0 placeables results
        xliff2_placeables_results = [
            r for r in results if r.get("filemask") == "xliff2/*-placeables.xliff"
        ]
        self.assertTrue(
            len(xliff2_placeables_results) > 0,
            "Should detect XLIFF 2.0 placeables format",
        )
        self.assertEqual(xliff2_placeables_results[0]["file_format"], "xliff2")
        self.assertEqual(
            xliff2_placeables_results[0]["file_format_params"]["xliff_placeables"],
            "placeables",
        )


class TOMLFormatVariantsTest(DiscoveryTestCase):
    def test_go_i18n_toml(self) -> None:
        """Test go-i18n-toml format detection."""
        finder = self.get_real_finder()
        discovery = TOMLDiscovery(finder)
        results = list(discovery.discover())

        # Find the go-i18n-toml result
        go_i18n_toml_results = [
            r for r in results if "go-i18n-en.toml" in r.get("template", "")
        ]
        self.assertTrue(
            len(go_i18n_toml_results) > 0, "Should detect go-i18n-toml format"
        )
        self.assertEqual(go_i18n_toml_results[0]["file_format"], "go-i18n-toml")

    def test_regular_toml(self) -> None:
        """Test regular TOML files remain as toml format."""
        finder = self.get_real_finder()
        discovery = TOMLDiscovery(finder)
        results = list(discovery.discover())

        # Find regular TOML results
        regular_toml_results = [
            r for r in results if "regular-en.toml" in r.get("template", "")
        ]
        self.assertTrue(
            len(regular_toml_results) > 0, "Should detect regular TOML format"
        )
        self.assertEqual(regular_toml_results[0]["file_format"], "toml")

    def test_corrupted_toml_handling(self) -> None:
        """Test that corrupted TOML files don't break discovery."""
        finder = self.get_real_finder()
        discovery = TOMLDiscovery(finder)
        # This should not raise an exception
        results = list(discovery.discover())

        # The discovery should still work even with corrupted files
        # The important thing is it doesn't crash
        # Check we got some results (the good TOML files)
        self.assertGreater(len(results), 0, "Should discover valid TOML files")


class FormatJSContentDetectionTest(DiscoveryTestCase):
    def test_formatjs_content_detection(self) -> None:
        """Test FormatJS format is detected based on JSON content."""
        # Create a mock JSON file with FormatJS structure
        test_json = {
            "greeting": {"defaultMessage": "Hello", "description": "A greeting"},
            "farewell": {"defaultMessage": "Goodbye", "description": "A farewell"},
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            # Create test file
            (tmppath / "en.json").write_text(json.dumps(test_json))
            (tmppath / "cs.json").write_text(json.dumps(test_json))

            finder = Finder(tmppath)
            discovery = JSONDiscovery(finder)
            results = list(discovery.discover())

            # Should detect as formatjs based on content
            formatjs_results = [
                r for r in results if r.get("file_format") == "formatjs"
            ]
            self.assertTrue(
                len(formatjs_results) > 0,
                "Should detect FormatJS based on JSON content structure",
            )


class XMLFormatNoOverlapTest(DiscoveryTestCase):
    def test_android_vs_cmp_vs_flatxml_no_overlap(self) -> None:  # ruff:ignore[too-many-locals]
        """Test that Android, CMP, and FlatXML discoveries don't overlap."""
        # Test Android resources (res/values pattern)
        android_paths = [
            "app/src/res/main/values/strings.xml",
            "app/src/res/main/values-cs/strings.xml",
        ]
        android_finder = self.get_finder(android_paths)
        android_discovery = AndroidDiscovery(android_finder)
        android_results = list(android_discovery.discover())
        cmp_discovery_android = CMPDiscovery(android_finder)
        cmp_results_android = list(cmp_discovery_android.discover())
        flatxml_discovery_android = FlatXMLDiscovery(android_finder)
        flatxml_results_android = list(flatxml_discovery_android.discover())

        # Android should detect, CMP and FlatXML should not
        self.assertGreater(
            len(android_results), 0, "Android should detect res/values XML files"
        )
        self.assertEqual(
            len(cmp_results_android),
            0,
            "CMP should not detect Android res/values XML files",
        )
        self.assertEqual(
            len(flatxml_results_android),
            0,
            "FlatXML should not detect Android res/values XML files without template",
        )

        # Test CMP resources (composeResources pattern)
        cmp_paths = [
            "common/src/commonMain/composeResources/values/strings.xml",
            "common/src/commonMain/composeResources/values-cs/strings.xml",
        ]
        cmp_finder = self.get_finder(cmp_paths)
        android_discovery_cmp = AndroidDiscovery(cmp_finder)
        android_results_cmp = list(android_discovery_cmp.discover())
        cmp_discovery = CMPDiscovery(cmp_finder)
        cmp_results = list(cmp_discovery.discover())
        flatxml_discovery_cmp = FlatXMLDiscovery(cmp_finder)
        flatxml_results_cmp = list(flatxml_discovery_cmp.discover())

        # CMP should detect, Android and FlatXML should not
        self.assertEqual(
            len(android_results_cmp),
            0,
            "Android should not detect CMP composeResources XML files",
        )
        self.assertGreater(
            len(cmp_results), 0, "CMP should detect composeResources XML files"
        )
        self.assertEqual(
            len(flatxml_results_cmp),
            0,
            "FlatXML should not detect CMP XML files without template",
        )

        # Test FlatXML (generic XML with template)
        flatxml_paths = [
            "strings/cs.xml",
            "strings/en.xml",
        ]
        flatxml_finder = self.get_finder(flatxml_paths)
        android_discovery_flat = AndroidDiscovery(flatxml_finder)
        android_results_flat = list(android_discovery_flat.discover())
        cmp_discovery_flat = CMPDiscovery(flatxml_finder)
        cmp_results_flat = list(cmp_discovery_flat.discover())
        flatxml_discovery = FlatXMLDiscovery(flatxml_finder)
        flatxml_results = list(flatxml_discovery.discover())

        # FlatXML should detect, Android and CMP should not
        self.assertEqual(
            len(android_results_flat),
            0,
            "Android should not detect generic XML files",
        )
        self.assertEqual(
            len(cmp_results_flat), 0, "CMP should not detect generic XML files"
        )
        self.assertGreater(
            len(flatxml_results), 0, "FlatXML should detect generic XML files"
        )
