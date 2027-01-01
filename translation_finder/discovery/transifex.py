# Copyright © Michal Čihař <michal@weblate.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Transifex configuration discovery."""

from __future__ import annotations

import re
from io import StringIO
from pathlib import Path, PureWindowsPath
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
from typing import TYPE_CHECKING, ClassVar

from translation_finder.api import register_discovery

from ._transifex import InterpolationBudget, InterpolationLimitError, TransifexConfig
from .base import DISCOVERY_MAX_CANDIDATES, BaseDiscovery, DiscoveryBudget
from .result import DiscoveryCandidate, DiscoveryLimit

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from .result import DiscoveryResult, FileFormatParams, ResultDict

TRANSIFEX_CONFIG_MAX_BYTES = 1024 * 1024
TRANSIFEX_CONFIG_MAX_FILES = 16
TRANSIFEX_CONFIG_MAX_LINE_BYTES = 4096
TRANSIFEX_CONFIG_TOTAL_MAX_BYTES = 1024 * 1024
TRANSIFEX_CONFIG_TOTAL_MAX_LINES = 32_768


@register_discovery
class TransifexDiscovery(BaseDiscovery):
    """Transifex configuration discovery."""

    origin = "Transifex"
    priority = 500

    typemap: ClassVar[dict[str, str]] = {
        "ANDROID": "aresource",
        "STRINGS": "strings",
        "CHROME": "webextension",
        "PO": "po",
        "PROPERTIES": "properties",
        "UNICODEPROPERTIES": "properties",
        "INI": "joomla",
        "KEYVALUEJSON": "json-nested",
        "MAGENTO": "csv",
        "DTD": "dtd",
        "PHP_ARRAY": "php",
        "QT": "ts",
        "RESX": "resx",
        "XLIFF": "xliff",
        "XLSX": "xlsx",
        "YAML_GENERIC": "yaml",
        "YML": "ruby-yaml",
    }
    format_params: ClassVar[dict[str, FileFormatParams]] = {
        "UNICODEPROPERTIES": {"properties_encoding": "utf-8"},
    }

    def extract_format(self, transifex: str) -> tuple[str, FileFormatParams | None]:
        """Convert Transifex format to Weblate."""
        transifex = transifex.upper()
        try:
            file_format = self.typemap[transifex]
        except KeyError:
            return "", None
        params = self.format_params.get(transifex)
        return file_format, params.copy() if params is not None else None

    @staticmethod
    def normalize_config_path(path: str) -> str:
        """Normalize path separators used in Transifex configuration."""
        return path.strip().replace("\\", "/")

    @classmethod
    def is_safe_config_path(cls, path: str) -> bool:
        """Check whether a Transifex configuration path stays in the repository."""
        normalized = cls.normalize_config_path(path)
        return not (
            normalized.startswith("/")
            or PureWindowsPath(normalized).drive
            or ".." in normalized.split("/")
        )

    def _is_safe_source(self, source: str) -> bool:
        """Check each existing component without following repository links."""
        parts = Path(source).parts
        if (
            not parts
            or not self.is_safe_config_path(source)
            or "\x00" in source
            or any(PureWindowsPath(part).drive for part in parts)
        ):
            return False
        if self.finder.is_mock:
            return True

        path = Path(self.finder.root)
        for index, part in enumerate(parts):
            path /= part
            try:
                info = path.lstat()
            except FileNotFoundError:
                # A source template can be created after discovery.
                return True
            except OSError:
                return False
            expected_type = S_ISREG if index == len(parts) - 1 else S_ISDIR
            if (
                not expected_type(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
            ):
                return False
        return True

    def extract_section(
        self, section: str, values: Mapping[str, str]
    ) -> ResultDict | None:
        """Extract single section from Transifex configuration."""
        if section in {"main", "DEFAULT"} or "file_filter" not in values:
            return None
        filemask = self.normalize_config_path(
            values["file_filter"].replace("<lang>", "*")
        )
        if filemask.count("*") != 1 or not self.is_safe_config_path(filemask):
            return None
        result: ResultDict = {
            "name": section,
            "filemask": filemask,
            "file_format": "",
        }

        if "type" in values:
            file_format, file_format_params = self.extract_format(values["type"])
            result["file_format"] = file_format
            if file_format_params is not None:
                result["file_format_params"] = file_format_params

        if not result["file_format"]:
            result["file_format"] = self.detect_format(result["filemask"])
        if not result["file_format"]:
            return None

        if "source_file" in values:
            template = self.normalize_config_path(values["source_file"])
            if not self._is_safe_source(template):
                return None
            if template.lower().endswith(".pot"):
                result["new_base"] = template
            else:
                result["template"] = template

        return result

    @staticmethod
    def get_language_regex(filemask: str, source_file: str) -> str | None:
        """Return filter excluding the source language matched by the file mask."""
        if filemask.count("*") != 1:
            return None

        prefix, suffix = filemask.split("*")
        if not source_file.startswith(prefix) or not source_file.endswith(suffix):
            return None

        language_end = len(source_file) - len(suffix) if suffix else len(source_file)
        language = source_file[len(prefix) : language_end]
        if not language or "/" in language:
            return None
        return rf"^(?!{re.escape(language)}$).+$"

    def discover(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryResult]:
        """Yield translation configurations matching Transifex configuration."""
        for result in super().discover(eager=eager, hint=hint):
            if (
                result.get("file_format") != "po"
                or "template" not in result
                or not result["template"].lower().endswith(".po")
            ):
                yield result
                continue

            template = result["template"]
            language_regex = self.get_language_regex(result["filemask"], template)

            bilingual = result.copy()
            del bilingual["template"]
            bilingual["new_base"] = template
            if language_regex is not None:
                bilingual["language_regex"] = language_regex
            yield bilingual

            monolingual = result.copy()
            monolingual["file_format"] = "po-mono"
            yield monolingual

    def _iter_config_contents(self) -> Generator[str]:
        """Validate complete configurations under shared byte and line limits."""
        remaining_bytes = TRANSIFEX_CONFIG_TOTAL_MAX_BYTES
        remaining_lines = TRANSIFEX_CONFIG_TOTAL_MAX_LINES
        for config_count, path in enumerate(
            self.finder.filter_files(
                "config",
                r"(?:.*/|^)\.tx",
                candidate_names=("config",),
            )
        ):
            if not remaining_lines or config_count >= TRANSIFEX_CONFIG_MAX_FILES:
                break
            sample = self._read_run_sniff_sample(path, TRANSIFEX_CONFIG_MAX_BYTES)
            if sample is None:
                continue
            content, complete = sample
            if not complete:
                continue
            if len(content) > remaining_bytes:
                continue
            remaining_bytes -= len(content)
            try:
                config_content = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            # Keep charging lines even after a long line disqualifies this file.
            oversized = False
            for line in StringIO(config_content, newline=None):
                if not remaining_lines:
                    return
                remaining_lines -= 1
                if not oversized:
                    oversized = (
                        len(line.rstrip("\r\n").encode("utf-8"))
                        > TRANSIFEX_CONFIG_MAX_LINE_BYTES
                    )
            if not oversized:
                yield config_content

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """Return matches from Transifex files under a shared section allowance."""
        interpolation_budget = InterpolationBudget()
        run_budget = self._run_discovery_budget or DiscoveryBudget(
            DISCOVERY_MAX_CANDIDATES
        )
        section_budget = DiscoveryBudget(run_budget.remaining_candidates)
        for config_content in self._iter_config_contents():
            config = TransifexConfig(config_content, section_budget)
            if section_budget.truncated:
                run_budget.reach_limit(DiscoveryLimit.CANDIDATES)
            try:
                for section, values in config.resources(
                    TRANSIFEX_CONFIG_MAX_LINE_BYTES, interpolation_budget
                ):
                    result = self.extract_section(section, values)
                    if result:
                        yield DiscoveryCandidate(result)
            except InterpolationLimitError:
                run_budget.reach_limit(DiscoveryLimit.TRANSIFEX_INTERPOLATION)
                return
            if section_budget.truncated:
                break
