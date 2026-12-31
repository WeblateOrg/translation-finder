# Copyright © Michal Čihař <michal@weblate.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Individual discovery rules for translation formats."""

from __future__ import annotations

import csv
import json
import re
import warnings
from io import StringIO
from itertools import islice, product
from typing import TYPE_CHECKING, ClassVar
from xml.parsers import expat

from translation_finder._paths import is_real_path
from translation_finder.api import register_discovery

from .base import (
    FORMAT_SNIFF_MAX_BYTES,
    FORMAT_SNIFF_MAX_FILES,
    BaseDiscovery,
    EncodingDiscovery,
    EnglishVariantsDiscovery,
    MonoTemplateDiscovery,
    SniffBudget,
)
from .result import DiscoveryCandidate

if TYPE_CHECKING:
    from collections.abc import Generator

    from translation_finder._paths import DiscoveryPath
    from translation_finder.finder import Finder

    from .result import DiscoveryResult, FileFormatParams, ResultDict

# Anchoring limits matching to one attempt per line, while the atomic group
# prevents retrying the match from every subsequent ``=>`` on that line.
LARAVEL_BYTES_RE = re.compile(
    rb"^(?>[^\n]*?=>)[^\n]*\|",
    re.MULTILINE,
)
GWT_PLURAL_RE = re.compile(r"^[^#!\s][^:=\n]*\[[a-zA-Z_]+\]\s*[:=]", re.MULTILINE)
CSV_DIALECT_SNIFF_MAX_CHARS = 1024
CSV_SAMPLE_ROWS = 100
SIMPLE_CSV_COLUMNS = 2
CSV_DELIMITERS = ",;\t"
CSV_QUOTECHARS = "\"'"
RUBY_YAML_ROOT_RE = re.compile(
    r'^(?:"(?P<double>[A-Za-z0-9_.@-]+)"|\'(?P<single>[A-Za-z0-9_.@-]+)\'|'
    r"(?P<plain>[A-Za-z0-9_.@-]+)):(?=[ \t]|$)"
)
YAML_LINE_BREAK_RE = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
YAML_SCAN_MAX_LINES = 16_384
TOML_MESSAGES_KEY = r'(?:messages|"messages"|\'messages\')'
TOML_ID_KEY = r'(?:id|"id"|\'id\')'
TOML_MESSAGES_RE = re.compile(rf"^\s*\[\[\s*{TOML_MESSAGES_KEY}\s*\]\]\s*$")
TOML_INLINE_MESSAGES_RE = re.compile(rf"^\s*{TOML_MESSAGES_KEY}\s*=\s*\[")
TOML_TABLE_RE = re.compile(r"^\s*\[")
TOML_ID_RE = re.compile(rf"\s*{TOML_ID_KEY}\s*=")
TOML_SPECIAL_RE = re.compile(r"""[#"']""")
TOML_INLINE_NONSPACE_RE = re.compile(r"\S")
TOML_INLINE_DELIMITER_RE = re.compile(r"[\[\]{},]")
TOML_SCAN_MAX_TOKENS = 16_384
TOML_SCAN_TOTAL_MAX_TOKENS = 65_536
JSON_DETECT_MAX_DICTS = 4096
JSON_DETECT_MAX_ENTRIES = 8192
JSON_DETECT_MAX_DEPTH = 2048
CSV_FIELDNAMES = {
    "context",
    "developer_comments",
    "fuzzy",
    "id",
    "id_hash",
    "location",
    "source",
    "source_plural_form",
    "target",
    "target_plural_form",
    "translator_comments",
}


class _XMLRootFoundError(Exception):
    """Stop XML parsing after the root element."""


class _XMLEntityDeclarationError(expat.ExpatError):
    """Reject custom entities during XML sampling."""


class _TomlScanLimitError(Exception):
    """Stop TOML format detection after excessive lexical work."""


class _TomlScanBudget:
    """Bound attacker-controlled TOML lines and tokens processed in Python."""

    def __init__(self) -> None:
        self.remaining = TOML_SCAN_TOTAL_MAX_TOKENS
        self.file_remaining = TOML_SCAN_MAX_TOKENS

    def consume(self) -> None:
        """Charge one line or lexical token, or stop format detection."""
        if self.remaining <= 0 or self.file_remaining <= 0:
            raise _TomlScanLimitError
        self.remaining -= 1
        self.file_remaining -= 1


def _deny_xml_entity(*_args: object) -> None:
    """Reject custom entities before Expat can expand them."""
    raise _XMLEntityDeclarationError


def _get_xml_root_version(content: str, root: str) -> str | None:
    """Return the expected root's version, an empty string if absent, or None for other roots."""
    version: str | None = None
    parser = expat.ParserCreate()

    def handle_start(name: str, attributes: dict[str, str]) -> None:
        nonlocal version
        if name == root or (root == "xliff" and name.endswith(":xliff")):
            version = attributes.get("version", "")
        raise _XMLRootFoundError

    parser.StartElementHandler = handle_start
    parser.EntityDeclHandler = _deny_xml_entity
    try:
        parser.Parse(content, False)  # ruff: ignore[boolean-positional-value-in-call]
    except _XMLRootFoundError:
        return version
    except expat.ExpatError:
        return None
    return None


def _has_xliff_placeables(content: str) -> bool:
    """Detect inline codes by local element name in the bounded XML sample."""
    found = False

    def handle_start(name: str, _attributes: dict[str, str]) -> None:
        nonlocal found
        if name.rpartition(":")[2] in {"pc", "sc", "ec", "ph"}:
            found = True

    parser = expat.ParserCreate()
    parser.StartElementHandler = handle_start
    parser.EntityDeclHandler = _deny_xml_entity
    try:
        parser.Parse(content, False)  # ruff: ignore[boolean-positional-value-in-call]
    except expat.ExpatError:
        return False
    return found


def _detect_utf32_encoding(content: bytes) -> str | None:
    """Detect standard UTF-32 byte orders from a BOM or XML opening marker."""
    if content.startswith((b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00")):
        return "utf-32"
    if content.startswith(b"\x00\x00\x00<"):
        return "utf-32-be"
    if content.startswith(b"<\x00\x00\x00"):
        return "utf-32-le"
    return None


def _decode_content(content: bytes) -> str:
    """Decode sampled file content."""
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return content.decode(encoding)
        except UnicodeError:
            continue
    return content.decode("iso-8859-1")


def _decode_sample_content(content: bytes) -> str:
    """Decode sampled file content, ignoring incomplete trailing bytes."""
    if encoding := _detect_utf32_encoding(content):
        return content[: len(content) - len(content) % 4].decode(
            encoding, errors="replace"
        )

    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        if error.end == len(content) and error.reason == "unexpected end of data":
            return content[: error.start].decode("utf-8-sig")

    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return content.decode("utf-16")
        except UnicodeDecodeError as error:
            if error.end == len(content) and error.reason == "truncated data":
                return content[: error.start].decode("utf-16")

    return content.decode("iso-8859-1")


def _read_binary_sample(
    finder: Finder,
    path: DiscoveryPath,
    size: int | None = None,
) -> bytes | None:
    """Read a bounded binary sample from a real finder path."""
    if size is None:
        size = FORMAT_SNIFF_MAX_BYTES
    if not is_real_path(path):
        return None
    try:
        with finder.open(path, "rb") as handle:
            return handle.read(size)
    except OSError:
        return None


def _read_binary_sniff_sample(
    finder: Finder,
    path: DiscoveryPath,
    size: int | None = None,
) -> tuple[bytes, bool] | None:
    """Read a bounded binary sample and report whether it is the complete file."""
    if size is None:
        size = FORMAT_SNIFF_MAX_BYTES
    if not is_real_path(path):
        return None
    try:
        with finder.open(path, "rb") as handle:
            content = handle.read(size + 1)
    except OSError:
        return None
    return content[:size], len(content) <= size


def _read_binary_sniff_content(
    finder: Finder,
    path: DiscoveryPath,
    size: int | None = None,
) -> bytes | None:
    """Read complete content only when it fits within the sniffing limit."""
    sample = _read_binary_sniff_sample(finder, path, size)
    if sample is None:
        return None
    content, complete = sample
    if not complete:
        return None
    return content


def _read_text_sample(
    finder: Finder,
    path: DiscoveryPath,
    size: int | None = None,
) -> str | None:
    """Read a text sample from a real finder path."""
    content = _read_binary_sample(finder, path, size)
    if content is None:
        return None
    return _decode_sample_content(content)


def _read_text_sniff_content(
    finder: Finder,
    path: DiscoveryPath,
    size: int | None = None,
) -> str | None:
    """Read complete text content only when it fits within the sniffing limit."""
    content = _read_binary_sniff_content(finder, path, size)
    if content is None:
        return None
    return _decode_content(content)


class _FormatSniffBudget(SniffBudget):
    """Bound aggregate format sniffing across files in one result."""

    def __init__(self, *, parent: SniffBudget | None = None) -> None:
        super().__init__(
            FORMAT_SNIFF_MAX_BYTES,
            FORMAT_SNIFF_MAX_FILES,
            parent=parent,
        )

    def read(
        self,
        finder: Finder,
        path: DiscoveryPath,
        size: int | None = None,
    ) -> tuple[bytes, bool] | None:
        """Read one format sample and charge it to all budgets."""
        allowance = self.reserve(FORMAT_SNIFF_MAX_BYTES if size is None else size)
        if allowance is None:
            return None
        sample = _read_binary_sniff_sample(finder, path, allowance)
        if sample is not None:
            self.charge(len(sample[0]))
        return sample


def _new_format_sniff_budget(discovery: BaseDiscovery) -> SniffBudget:
    """Create a per-result format budget linked to the discovery run."""
    return _FormatSniffBudget(
        parent=discovery._run_sniff_budget,  # ruff: ignore[private-member-access]
    )


def _parse_csv_rows(text: str) -> list[list[str]] | None:
    """Parse rows from a decoded CSV sample."""
    if not text or not any(delimiter in text for delimiter in ",;\t"):
        return None

    delimiter, quotechar, skipinitialspace = _detect_csv_dialect(
        text[:CSV_DIALECT_SNIFF_MAX_CHARS]
    )

    rows: list[list[str]] = []
    try:
        for row in islice(
            csv.reader(
                StringIO(text),
                delimiter=delimiter,
                quotechar=quotechar,
                skipinitialspace=skipinitialspace,
            ),
            10 * CSV_SAMPLE_ROWS,
        ):
            if not any(row):
                continue
            rows.append(row)
            if len(rows) >= CSV_SAMPLE_ROWS:
                break
    except csv.Error:
        return None
    return rows


def _read_csv_rows(finder: Finder, path: DiscoveryPath) -> list[list[str]] | None:
    """Read and parse a small CSV sample."""
    text = _read_text_sample(finder, path)
    if text is None:
        return None
    return _parse_csv_rows(text)


def _csv_dialect_syntax_score(
    sample: str, delimiter: str, quotechar: str, *, skipinitialspace: bool
) -> tuple[int, int]:
    """Score quote and whitespace syntax for a possible CSV dialect."""
    field_prefix = delimiter + (" " if skipinitialspace else "") + quotechar
    quote_starts = sample.count(field_prefix)
    quote_starts += sum(
        line.lstrip(" ").startswith(quotechar)
        if skipinitialspace
        else line.startswith(quotechar)
        for line in sample.splitlines()
    )
    delimiter_count = sample.count(delimiter)
    spaced_delimiters = sample.count(delimiter + " ")
    spacing_score = 2 * spaced_delimiters - delimiter_count
    if not skipinitialspace:
        spacing_score = -spacing_score
    return quote_starts, spacing_score


def _csv_width_counts(
    sample: str, delimiter: str, quotechar: str, *, skipinitialspace: bool
) -> dict[int, int]:
    """Count parsed row widths for a possible CSV dialect."""
    widths: dict[int, int] = {}
    try:
        for position, row in enumerate(
            csv.reader(
                StringIO(sample),
                delimiter=delimiter,
                quotechar=quotechar,
                skipinitialspace=skipinitialspace,
            )
        ):
            if position >= CSV_SAMPLE_ROWS:
                break
            if any(row):
                width = len(row)
                widths[width] = widths.get(width, 0) + 1
    except csv.Error:
        return {}
    return widths


def _detect_csv_dialect(sample: str) -> tuple[str, str, bool]:
    """Detect supported CSV dialect fields without regex-based sniffing."""
    best_dialect = (",", '"', False)
    best_score = (0, 0, 0, 0)
    for delimiter, quotechar, skipinitialspace in product(
        CSV_DELIMITERS, CSV_QUOTECHARS, (False, True)
    ):
        widths = _csv_width_counts(
            sample,
            delimiter,
            quotechar,
            skipinitialspace=skipinitialspace,
        )
        syntax_score = _csv_dialect_syntax_score(
            sample,
            delimiter,
            quotechar,
            skipinitialspace=skipinitialspace,
        )
        for width, count in widths.items():
            score = (count, -width, *syntax_score)
            if width > 1 and score > best_score:
                best_score = score
                best_dialect = (delimiter, quotechar, skipinitialspace)
    return best_dialect


def _iter_yaml_lines(content: str) -> Generator[str]:
    """Yield lines without allocating a list for the whole sniffed sample."""
    start = 0
    for separator in YAML_LINE_BREAK_RE.finditer(content):
        yield content[start : separator.start()]
        start = separator.end()
    if start < len(content):
        yield content[start:]


def _get_ruby_yaml_root_key(content: str) -> str | None:
    """Return a conventional single Ruby-YAML root key without parsing YAML."""
    root_key: str | None = None
    document_ended = False
    for line_number, line in enumerate(_iter_yaml_lines(content), 1):
        if line_number > YAML_SCAN_MAX_LINES:
            return None
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if document_ended:
            return None
        if root_key is None:
            if stripped == "---" or stripped.startswith(("%", "--- #")):
                continue
            if line[0].isspace() or not (match := RUBY_YAML_ROOT_RE.match(line)):
                return None
            root_key = next(value for value in match.groupdict().values() if value)
            continue
        if stripped == "...":
            document_ended = True
        elif not line[0].isspace():
            return None
    return root_key


def _toml_line_code(
    line: str, multiline_quote: str | None, budget: _TomlScanBudget
) -> tuple[str, str | None]:
    """Return TOML syntax outside strings and the multiline string state."""
    code: list[str] = []
    position = 0
    while position < len(line):
        if multiline_quote is not None:
            end = _find_toml_multiline_end(line, multiline_quote, position, budget)
            if end == -1:
                return "".join(code), multiline_quote
            position = end + len(multiline_quote)
            multiline_quote = None
            continue

        match = TOML_SPECIAL_RE.search(line, position)
        if match is None:
            code.append(line[position:])
            break
        marker = match.start()
        code.append(line[position:marker])
        budget.consume()

        if line[marker] == "#":
            break
        if line.startswith(('"""', "'''"), marker):
            multiline_quote = line[marker : marker + 3]
            position = marker + 3
            continue
        quote = line[marker]
        if quote == '"':
            end = _find_toml_basic_string_end(line, marker + 1, budget)
        else:
            end = line.find(quote, marker + 1)
            if end != -1:
                budget.consume()
        position = len(line) if end == -1 else end + 1
        width = position - marker
        is_key = (
            end != -1
            and width in {4, 10}
            and line[marker + 1 : end] in {"id", "messages"}
        )
        code.append(line[marker:position] if is_key else quote * 2)
    return "".join(code), multiline_quote


def _toml_trailing_backslashes(
    line: str, start: int, end: int, budget: _TomlScanBudget
) -> int:
    """Count backslashes immediately preceding a delimiter."""
    count = 0
    position = end - 1
    while position >= start and line[position] == "\\":
        budget.consume()
        count += 1
        position -= 1
    return count


def _find_toml_basic_string_end(line: str, start: int, budget: _TomlScanBudget) -> int:
    """Find an unescaped TOML basic string delimiter."""
    position = line.find('"', start)
    while position != -1:
        budget.consume()
        if _toml_trailing_backslashes(line, start, position, budget) % 2 == 0:
            break
        position = line.find('"', position + 1)
    return position


def _find_toml_multiline_end(
    line: str, quote: str, start: int, budget: _TomlScanBudget
) -> int:
    """Find an unescaped TOML multiline string delimiter."""
    position = line.find(quote, start)
    while position != -1 and quote == '"""':
        budget.consume()
        if _toml_trailing_backslashes(line, start, position, budget) % 2 == 0:
            break
        position = line.find(quote, position + 1)
    if position != -1 and quote != '"""':
        budget.consume()
    return position


def _is_go_i18n_toml(content: str, budget: _TomlScanBudget | None = None) -> bool:
    """Detect go-i18n TOML using a bounded, linear lexical scan."""
    if "messages" not in content or "id" not in content:
        return False

    if budget is None:
        budget = _TomlScanBudget()
    budget.file_remaining = TOML_SCAN_MAX_TOKENS
    try:
        return _scan_go_i18n_toml(content, budget)
    except _TomlScanLimitError:
        return False


def _scan_go_i18n_toml(content: str, budget: _TomlScanBudget) -> bool:
    """Scan TOML content for the go-i18n message structure."""
    in_messages = False
    at_root = True
    inline_stack: list[str] | None = None
    inline_expects_key = False
    multiline_quote: str | None = None
    for line in content.splitlines():
        budget.consume()
        code, multiline_quote = _toml_line_code(line, multiline_quote, budget)
        if not code.strip():
            continue
        if inline_stack is not None:
            found, inline_expects_key = _scan_toml_inline_message(
                code,
                inline_stack,
                expects_key=inline_expects_key,
                budget=budget,
            )
            if found:
                return True
            if not inline_stack:
                return False
            continue
        if not in_messages:
            if TOML_MESSAGES_RE.fullmatch(code) is not None:
                in_messages = True
                continue
            if at_root and (match := TOML_INLINE_MESSAGES_RE.match(code)):
                inline_stack = ["["]
                found, inline_expects_key = _scan_toml_inline_message(
                    code[match.end() :],
                    inline_stack,
                    expects_key=False,
                    budget=budget,
                )
                if found:
                    return True
                if not inline_stack:
                    return False
                continue
            if TOML_TABLE_RE.match(code):
                at_root = False
            continue
        if (result := _toml_message_table_result(code)) is not None:
            return result
    return False


def _toml_message_table_result(code: str) -> bool | None:
    """Return a decision when a go-i18n messages table starts or ends."""
    if TOML_ID_RE.match(code):
        return True
    if TOML_TABLE_RE.match(code):
        return False
    return None


def _scan_toml_inline_message(
    code: str,
    stack: list[str],
    *,
    expects_key: bool,
    budget: _TomlScanBudget,
) -> tuple[bool, bool]:
    """Scan the first table in an inline go-i18n messages array."""
    closing = {"[": "]", "{": "}"}
    position = 0
    while match := TOML_INLINE_NONSPACE_RE.search(code, position):
        position = match.start()
        budget.consume()
        character = code[position]
        if stack == ["[", "{"] and expects_key and TOML_ID_RE.match(code, position):
            return True, False
        if stack == ["["]:
            if character != "{":
                stack.clear()
                return False, False
            stack.append(character)
            expects_key = True
            position += 1
            continue
        if character in closing:
            stack.append(character)
        elif character in closing.values():
            if not stack or closing[stack[-1]] != character:
                stack.clear()
                return False, False
            closes_message = stack == ["[", "{"]
            stack.pop()
            if closes_message or not stack:
                stack.clear()
                return False, False
        elif stack == ["[", "{"]:
            expects_key = character == ","
        if character in "[]{},":
            position += 1
        elif match := TOML_INLINE_DELIMITER_RE.search(code, position + 1):
            position = match.start()
        else:
            break
    return False, expects_key


def _csv_header(rows: list[list[str]]) -> list[str]:
    """Return normalized CSV header if it looks like a Weblate CSV header."""
    if not rows:
        return []
    header = [field.strip().lower() for field in rows[0]]
    if header and all(field in CSV_FIELDNAMES for field in header):
        return header
    return []


def _is_csv_multi(rows: list[list[str]]) -> bool:
    """Check whether CSV rows look like a multivalue CSV file."""
    header = _csv_header(rows)
    if not header:
        return False

    if "context" not in header:
        return False
    if "source" in header:
        key_indexes: tuple[int, ...]
        key_indexes = (header.index("context"), header.index("source"))
    elif "target" in header:
        key_indexes = (header.index("context"),)
    else:
        return False

    seen: set[tuple[str, ...]] = set()
    for row in rows[1:]:
        if len(row) <= max(key_indexes):
            continue
        key = tuple(row[index] for index in key_indexes)
        if key in seen:
            return True
        seen.add(key)
    return False


def _is_csv_simple(rows: list[list[str]]) -> bool:
    """Check whether CSV rows look like a simple two-column CSV file."""
    if not rows or any(len(row) != SIMPLE_CSV_COLUMNS for row in rows):
        return False
    header = _csv_header(rows)
    return not header or set(header) <= {"context", "id", "source", "target"}


def _detect_csv_format(
    discovery: BaseDiscovery, candidate: DiscoveryCandidate
) -> str | None:
    """Detect CSV format variants based on file content."""
    detected_simple = False
    budget = _new_format_sniff_budget(discovery)
    for path in discovery._result_paths(  # ruff: ignore[private-member-access]
        candidate
    ):
        if budget.exhausted:
            break
        sample = budget.read(discovery.finder, path)
        if sample is None:
            continue
        rows = _parse_csv_rows(_decode_sample_content(sample[0]))
        if rows is None:
            continue
        if _is_csv_multi(rows):
            return "csv-multi"
        detected_simple |= _is_csv_simple(rows)
    if detected_simple:
        return "csv-simple"
    return None


@register_discovery
class GettextDiscovery(BaseDiscovery):
    """Gettext PO files discovery."""

    file_format = "po"
    mask = "*.po"
    new_base_mask = "*.pot"

    def discover(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryResult]:
        """Yield translation configurations matching this discovery."""
        for result in super().discover(eager=eager, hint=hint):
            if "template" not in result:
                yield result
                continue
            bi = result.copy()
            del bi["template"]
            yield bi
            mono = result.copy()
            mono["file_format"] = "po-mono"
            yield mono

    def fill_in_new_base(self, result: ResultDict) -> None:
        """Extend the result for new_base and intermediate parameters."""
        super().fill_in_new_base(result)
        if "new_base" not in result:
            pot_names = [
                result["filemask"].replace("po/*/", "pot/") + "t",
                result["filemask"].replace("*", "templates") + "t",
                result["filemask"].replace(".*", ""),
                result["filemask"].replace("_*", ""),
                result["filemask"].replace("-*", ""),
            ]
            for pot_name in pot_names:
                if self.finder.has_file(pot_name):
                    result["new_base"] = pot_name
                    break


@register_discovery
class XliffDiscovery(BaseDiscovery):
    """XLIFF files discovery."""

    file_format = "xliff"
    mask = ("*.xliff", "*.xlf", "*.sdlxliff", "*.mxliff", "*.poxliff")

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        path = next(self._result_paths(candidate), None)

        if path is None or not is_real_path(path):
            return

        sample = _new_format_sniff_budget(self).read(self.finder, path)
        if sample is None:
            return
        content, _complete = sample
        decoded = _decode_sample_content(content)
        version = _get_xml_root_version(decoded, "xliff")
        if version in {"2.0", "2.1"}:
            result["file_format"] = "xliff2"
            params = result.setdefault("file_format_params", {})
            if _has_xliff_placeables(decoded):
                params["xliff_placeables"] = "placeables"
            else:
                params["xliff_placeables"] = "plain"
        elif b'restype="x-gettext' in content:
            result["file_format"] = "poxliff"
        elif (
            b"NSStringPluralRuleType" in content
            or b'original="Localizable.strings"' in content
            or b":dict" in content
        ):
            result["file_format"] = "apple-xliff"
        elif b"<x " not in content and b"<g " not in content:
            result["file_format"] = "xliff"
            result.setdefault("file_format_params", {})["xliff_placeables"] = "plain"


@register_discovery
class JoomlaDiscovery(BaseDiscovery):
    """Joomla files discovery."""

    file_format = "joomla"
    mask = "*.ini"


@register_discovery
class CSVDiscovery(MonoTemplateDiscovery):
    """CSV files discovery."""

    file_format = "csv"
    mask = "*.csv"

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        detected = _detect_csv_format(self, candidate)
        if detected is not None:
            result["file_format"] = detected

    def discover(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryResult]:
        """Yield translation configurations matching this discovery."""
        for result in super().discover(eager=eager, hint=hint):
            if "template" not in result:
                yield result
                continue
            bilingual = result.copy()
            del bilingual["template"]
            yield bilingual
            yield result


@register_discovery
class WebExtensionDiscovery(BaseDiscovery):
    """web extension files discovery."""

    file_format = "webextension"
    mask = "messages.json"


@register_discovery
class AndroidDiscovery(BaseDiscovery):
    """Android string files discovery."""

    file_format = "aresource"

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        It is expected to contain duplicates.
        """
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r"(strings.*|.*strings)\.xml",
            ".*/values",
            candidate_suffixes=(".xml",),
        ):
            # Skip Compose Multiplatform resources
            if "composeResources" in path.as_posix():
                continue

            mask = list(path.parts)
            mask[-2] = "values-*"

            yield DiscoveryCandidate(
                {"filemask": "/".join(mask), "template": path.as_posix()}, [path]
            )

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if "template" not in result:
            return

        path = next(self._result_paths(candidate), None)

        if path is None or not is_real_path(path):
            return

        sample = _new_format_sniff_budget(self).read(self.finder, path)
        if sample is not None and b"<plural " in sample[0]:
            result["file_format"] = "moko-resource"


@register_discovery
class MOKODiscovery(BaseDiscovery):
    """Mobile Kotlin resources discovery."""

    file_format = "moko-resource"

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        It is expected to contain duplicates.
        """
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r"(strings|plurals)\.xml",
            ".*/resources/mr/base",
            candidate_names=("strings.xml", "plurals.xml"),
        ):
            mask = list(path.parts)
            mask[-2] = "*"

            yield DiscoveryCandidate(
                {"filemask": "/".join(mask), "template": path.as_posix()}, [path]
            )


@register_discovery
class OSXDiscovery(EncodingDiscovery):
    """OSX string properties files discovery."""

    file_format: ClassVar[str] = "strings"
    file_format_params: ClassVar[FileFormatParams | None] = {
        "strings_encoding": "utf-8",
    }
    encoding_parameter: ClassVar[str] = "strings_encoding"
    encoding_map: ClassVar[dict[str, str]] = {
        "utf_8": "utf-8",
        "utf_16": "utf-16",
    }

    def possible_templates(self, language: str, mask: str) -> Generator[str]:
        """Yield possible template filenames."""
        yield mask.replace("*", "Base")
        yield from super().possible_templates(language, mask)

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        It is expected to contain duplicates.
        """
        groups: dict[tuple[tuple[str, ...], str], list[tuple[str, DiscoveryPath]]] = {}
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r".*\.strings",
            candidate_suffixes=(".strings",),
        ):
            parent = path.parent
            if "/" not in parent.as_posix() or not parent.name.lower().endswith(
                ".lproj"
            ):
                continue
            locale = path.parts[-2][:-6]
            if locale.lower() != "base" and not self.is_language_code(locale):
                continue
            key = (path.parts[:-2], path.parts[-1])
            groups.setdefault(key, []).append((locale, path))

        for matches in groups.values():
            template = next(
                (
                    path
                    for locale, path in matches
                    if locale.lower() == "base"
                    or re.fullmatch(r"en(?:-[a-z]{2})?", locale, re.IGNORECASE)
                ),
                None,
            )
            if template is None:
                continue
            mask = list(template.parts)
            mask[-2] = "*.lproj"
            result: ResultDict = {
                "filemask": "/".join(mask),
                "template": template.as_posix(),
            }
            yield DiscoveryCandidate(result, [path for _locale, path in matches])

        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r"base\.strings",
            candidate_names=("base.strings",),
        ):
            mask = list(path.parts)
            mask[-1] = "*.strings"

            yield DiscoveryCandidate(
                {"filemask": "/".join(mask), "template": path.as_posix()}, [path]
            )


@register_discovery
class StringsdictDiscovery(BaseDiscovery):
    """Stringsdict files discovery."""

    file_format = "stringsdict"

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        It is expected to contain duplicates.
        """
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r".*\.stringsdict",
            r".*/(base|en)\.lproj",
            candidate_suffixes=(".stringsdict",),
        ):
            mask = list(path.parts)
            mask[-2] = "*.lproj"

            yield DiscoveryCandidate(
                {"filemask": "/".join(mask), "template": path.as_posix()}, [path]
            )


@register_discovery
class JavaDiscovery(EncodingDiscovery):
    """Java string properties files discovery."""

    file_format = "properties"
    encoding_parameter: ClassVar[str] = "properties_encoding"
    encoding_parameters_by_format: ClassVar[dict[str, str]] = {
        "properties": "properties_encoding",
        "gwt": "gwt_encoding",
    }
    encoding_map: ClassVar[dict[str, str]] = {
        "utf_8": "utf-8",
        "utf_16": "utf-16",
    }
    mask = ("*_*.properties", "*.properties")

    def possible_templates(self, language: str, mask: str) -> Generator[str]:
        """Yield possible template filenames."""
        yield mask.replace("_*", "")
        yield from super().possible_templates(language, mask)

    def _is_xwiki_bundle(self, template: str) -> bool:
        """Recognize resource bundles in a module or its parent checkout."""
        parts = template.split("/")
        return (
            parts[-1] == "ApplicationResources.properties"
            and "/src/main/resources/" in f"/{template}"
            and any(
                part == "xwiki" or part.startswith("xwiki-")
                for part in (self.finder.root.name, *parts[:-1])
            )
        )

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """Include conventional source-only XWiki Java bundles."""
        candidates = super().get_masks(eager=eager, hint=hint)
        if eager:
            yield from candidates
            return

        seen: set[str] = set()
        for candidate in candidates:
            seen.add(candidate.result["filemask"])
            yield candidate

        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r"applicationresources\.properties",
            r"(?:.*/)?src/main/resources(?:/.*)?",
            candidate_names=("ApplicationResources.properties",),
        ):
            template = path.as_posix()
            filemask = f"{template.removesuffix('.properties')}_*.properties"
            if filemask not in seen and self._is_xwiki_bundle(template):
                yield DiscoveryCandidate(
                    {
                        "filemask": filemask,
                        "template": template,
                        "file_format": "xwiki-java-properties",
                    },
                    [path],
                )

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if "file_format" not in result or result["file_format"] == "properties":
            variant = self._detect_properties_variant(candidate)
            if variant is not None:
                result["file_format"] = variant
        if result.get("file_format") == "xwiki-java-properties":
            self.normalize_encoding_parameters(result)
        else:
            self.adjust_encoding(candidate)

    def _detect_properties_variant(self, candidate: DiscoveryCandidate) -> str | None:
        """Classify a Java bundle before spending budget on charset detection."""
        if self._is_xwiki_bundle(candidate.result.get("template", "")):
            return "xwiki-java-properties"
        budget = _new_format_sniff_budget(self)
        for path in self._result_paths(candidate):
            if budget.exhausted:
                break
            sample = budget.read(self.finder, path)
            if sample is None:
                continue
            content = _decode_sample_content(sample[0])
            if (
                "xwiki" in path.as_posix().lower()
                or "XWiki Core localization" in content
                or "# XWiki" in content
            ):
                return "xwiki-java-properties"
            if GWT_PLURAL_RE.search(content):
                return "gwt"
        return None


@register_discovery
class QtDiscovery(BaseDiscovery):
    """Qt Linguist files discovery."""

    file_format = "ts"
    mask = "*.ts"
    new_base_mask = "*.ts"

    def include_candidate(self, candidate: DiscoveryCandidate, *, eager: bool) -> bool:
        """Confirm a Qt root in automatic discovery and detect its version."""
        result = candidate.result
        budget = _new_format_sniff_budget(self)
        new_base = result.get("new_base")
        template = result.get("template")
        confirmed: tuple[str, str] | None = None
        template_confirmed = False
        for path in self._result_paths(candidate, preferred=new_base):
            if not is_real_path(path):
                continue
            name = path.as_posix()
            if budget.exhausted or (confirmed is not None and name != template):
                break
            sample = budget.read(self.finder, path)
            if sample is None:
                continue
            version = _get_xml_root_version(_decode_sample_content(sample[0]), "TS")
            if version is not None:
                confirmed = confirmed or (name, version)
                if name == template:
                    template_confirmed = True
                    break
        if confirmed is None:
            return candidate.hinted or not any(map(is_real_path, candidate.paths))
        if not template_confirmed and not candidate.hinted:
            result.pop("template", None)
        result["new_base"], version = confirmed
        result["file_format"] = "ts1" if version.startswith("1.") else "ts"
        return True


@register_discovery
class RESXDiscovery(BaseDiscovery):
    """RESX files discovery."""

    file_format = "resx"
    mask = ("resources.resx", "resources.resw")

    def possible_templates(self, language: str, mask: str) -> Generator[str]:
        """Yield possible template filenames."""
        yield mask.replace(".*", "")
        yield from super().possible_templates(language, mask)

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        It is expected to contain duplicates.
        """
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r".*\..*\.res[xw]",
            candidate_suffixes=(".resx", ".resw"),
        ):
            mask = list(path.parts)
            base, code, ext = mask[-1].rsplit(".", 2)
            if not self.is_language_code(code):
                continue
            mask[-1] = f"{base}.*.{ext}"
            yield DiscoveryCandidate({"filemask": "/".join(mask)}, [path])
        yield from super().get_masks(eager=eager, hint=hint)


@register_discovery
class ResourceDictionaryDiscovery(BaseDiscovery):
    """ResourceDictionary files discovery."""

    file_format = "resourcedictionary"
    mask = "*.xaml"
    new_base_mask = "*.xaml"


@register_discovery
class AppStoreDiscovery(EnglishVariantsDiscovery):
    """App store metadata."""

    file_format = "appstore"
    mask = ""

    def filter_files(self) -> Generator[DiscoveryPath]:
        """Filter possible file matches."""
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            "short_description.txt|full_description.txt|title.txt|description.txt|name.txt",
            candidate_names=(
                "short_description.txt",
                "full_description.txt",
                "title.txt",
                "description.txt",
                "name.txt",
            ),
        ):
            yield path.parent
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r".*\.txt",
            ".*/changelogs",
            candidate_suffixes=(".txt",),
        ):
            yield path.parent.parent

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        App store metadata is represented by language directories, so eager
        discovery should keep the regular directory mask behavior.
        """
        yield from super().get_masks(eager=False, hint=hint)

    def has_storage(self, name: str) -> bool:
        """Check whether finder has a storage."""
        return self.finder.has_dir(name)


@register_discovery
class JSONDiscovery(BaseDiscovery):
    """JSON files discovery."""

    file_format = "json-nested"
    mask = "*.json"

    @staticmethod
    def _parse_json_data(content: bytes) -> object | None:
        """Parse JSON data from complete binary content."""
        try:
            return json.loads(_decode_content(content))
        except (OSError, RecursionError, ValueError):
            return None

    def read_json_data(self, path: DiscoveryPath) -> object | None:
        """Read and parse a complete JSON file."""
        sample = _new_format_sniff_budget(self).read(self.finder, path)
        if sample is None or not sample[1]:
            return None
        return self._parse_json_data(sample[0])

    def has_template_less_content(self, candidate: DiscoveryCandidate) -> bool:
        """Check whether a template-less JSON result looks translatable."""
        budget = _new_format_sniff_budget(self)
        for path in self._result_paths(candidate):
            if not is_real_path(path):
                return True

            if budget.exhausted:
                return True

            sample = budget.read(self.finder, path)
            if sample is None:
                continue
            content, complete = sample
            if not complete:
                return True
            data = self._parse_json_data(content)
            if isinstance(data, dict):
                detected, incomplete = self._detect_dict_with_status(data)
                if detected is not None or incomplete:
                    return True
        return False

    def include_candidate(self, candidate: DiscoveryCandidate, *, eager: bool) -> bool:
        """Drop template-less candidates without translatable JSON content."""
        return (
            eager
            or "template" in candidate.result
            or self.has_template_less_content(candidate)
        )

    @staticmethod
    def is_go_i18n_v2_dict(data: dict) -> bool:
        """Check if dict matches go-i18n-v2 format pattern."""
        return "hash" in data and (
            "message" in data or "one" in data or "other" in data
        )

    def _detect_top_level_format(self, data: dict) -> str | None:
        """Detect formats that are only determined from the top-level object."""
        if "lang" in data and "messages" in data:
            return "gotext"
        # go-i18n-v2 detection at top level
        if self.is_go_i18n_v2_dict(data):
            return "go-i18n-json-v2"
        # Nextcloud JSON format detection
        if (
            "translations" in data
            and isinstance(data["translations"], list)
            and len(data["translations"]) > 0
        ):
            first = data["translations"][0]
            if isinstance(first, dict) and "key" in first:
                return "nextcloud-json"
        # RESJSON format detection
        if "_strings" in data or "_locales" in data:
            return "resjson"
        return None

    def _detect_first_level_format(self, value: dict) -> str | None:
        if "message" in value and "description" in value:
            return "webextension"
        if "defaultMessage" in value and "description" in value:
            return "formatjs"
        # go-i18n-v2 detection in nested objects
        if self.is_go_i18n_v2_dict(value):
            return "go-i18n-json-v2"
        return None

    @staticmethod
    def _detect_i18next_format(key: str, value: str) -> str | None:
        if key.endswith(("_one", "_many", "_other")):
            return "i18nextv4"
        if key.endswith("_plural") or "{{" in value:
            return "i18next"
        return None

    def _detect_nested_format(  # ruff: ignore[too-many-branches, too-many-return-statements]
        self, data: dict, level: int
    ) -> tuple[str | None, bool]:
        i18next = False
        i18nextv4 = False
        all_strings = True
        seen: set[int] = set()
        stack = [(data, level)]
        inspected_entries = 0

        while stack:
            current, current_level = stack.pop()
            current_id = id(current)
            if current_id in seen:
                continue
            if (
                current_level > JSON_DETECT_MAX_DEPTH
                or len(seen) >= JSON_DETECT_MAX_DICTS
            ):
                return None, True
            seen.add(current_id)
            scan_strings = True
            # Single loop to detect nested formats and i18next patterns
            for key, value in current.items():
                if inspected_entries >= JSON_DETECT_MAX_ENTRIES:
                    return None, True
                inspected_entries += 1
                if isinstance(value, dict):
                    stack.append((value, current_level + 1))
                # Check for nested formats at level 0
                if (
                    current_level == 0
                    and isinstance(value, dict)
                    and (detected := self._detect_first_level_format(value))
                ):
                    return detected, False

                # Check for i18next patterns
                if not isinstance(key, str):
                    if current is data:
                        all_strings = False
                    scan_strings = False
                if not scan_strings:
                    continue
                if not isinstance(value, str):
                    if current is data:
                        all_strings = False
                    continue

                detected = self._detect_i18next_format(key, value)
                i18nextv4 |= detected == "i18nextv4"
                i18next |= detected == "i18next"

        if i18nextv4:
            return "i18nextv4", False
        if i18next:
            return "i18next", False
        if all_strings:
            return "json", False
        return None, False

    def _detect_dict_with_status(self, data: dict) -> tuple[str | None, bool]:
        """Detect JSON variant and whether inspection stopped at a work limit."""
        top_level_format = self._detect_top_level_format(data)
        if top_level_format is not None:
            return top_level_format, False
        return self._detect_nested_format(data, 0)

    def detect_dict(self, data: dict) -> str | None:
        """Detect JSON variant based on JSON content."""
        return self._detect_dict_with_status(data)[0]

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if "template" not in result:
            return

        path = next(self._result_paths(candidate), None)

        if path is None or not is_real_path(path):
            return

        sample = _new_format_sniff_budget(self).read(self.finder, path)
        if sample is None or not sample[1]:
            return
        content = sample[0]
        try:
            data = json.loads(content.decode())
        except (RecursionError, UnicodeError, ValueError) as error:
            warnings.warn(f"Could not parse JSON: {error}", stacklevel=0)
            return
        if (
            isinstance(data, list)
            and len(data) > 0
            and isinstance(data[0], dict)
            and "id" in data[0]
        ):
            result["file_format"] = "go-i18n-json"
            return
        if not isinstance(data, dict):
            return

        detected = self.detect_dict(data)

        if detected is not None:
            result["file_format"] = detected


@register_discovery
class FluentDiscovery(BaseDiscovery):
    """Fluent files discovery."""

    file_format = "fluent"
    mask = "*.ftl"

    def get_language_aliases(self, language: str) -> list[str]:
        """Language code aliases."""
        result = super().get_language_aliases(language)
        if language == "en":
            result.append("en-US")
        return result


@register_discovery
class YAMLDiscovery(BaseDiscovery):
    """YAML files discovery."""

    file_format = "yaml"
    mask = ("*.yml", "*.yaml")

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if "template" not in result:
            return

        path = next(self._result_paths(candidate), None)

        if path is None or not is_real_path(path):
            return

        sample = _new_format_sniff_budget(self).read(self.finder, path)
        if sample is None or not sample[1]:
            return
        content = _decode_content(sample[0])
        key = _get_ruby_yaml_root_key(content)
        if key is None:
            return
        if "filemask" in result:
            if result["filemask"].replace("*", key) == result["template"]:
                result["file_format"] = "ruby-yaml"
        elif key in result["template"]:
            result["file_format"] = "ruby-yaml"


@register_discovery
class SRTDiscovery(MonoTemplateDiscovery):
    """SRT subtitle files discovery."""

    file_format = "srt"
    mask = "*.srt"


@register_discovery
class SUBDiscovery(MonoTemplateDiscovery):
    """SUB subtitle files discovery."""

    file_format = "sub"
    mask = "*.sub"


@register_discovery
class ASSDiscovery(MonoTemplateDiscovery):
    """ASS subtitle files discovery."""

    file_format = "ass"
    mask = "*.ass"


@register_discovery
class SSADiscovery(MonoTemplateDiscovery):
    """SSA subtitle files discovery."""

    file_format = "ssa"
    mask = "*.ssa"


@register_discovery
class PHPDiscovery(MonoTemplateDiscovery):
    """PHP files discovery."""

    file_format = "php"
    mask = "*.php"

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if "template" not in result:
            return

        path = next(self._result_paths(candidate), None)

        if path is None or not is_real_path(path):
            return

        sample = _new_format_sniff_budget(self).read(self.finder, path)
        content = sample[0] if sample is not None else None
        if (
            content is not None
            and b"return [" in content
            and LARAVEL_BYTES_RE.search(content)
        ):
            result["file_format"] = "laravel"


@register_discovery
class IDMLDiscovery(MonoTemplateDiscovery):
    """IDML files discovery."""

    file_format = "idml"
    mask = ("*.idml", "*.idms")


@register_discovery
class HTMLDiscovery(MonoTemplateDiscovery):
    """HTML files discovery."""

    file_format = "html"
    mask = ("*.html", "*.htm")
    requires_template = True


@register_discovery
class TXTDiscovery(MonoTemplateDiscovery, EnglishVariantsDiscovery):
    """TXT files discovery."""

    file_format = "txt"
    mask = "*.txt"

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if _detect_csv_format(self, candidate) == "csv-simple":
            result["file_format"] = "csv-simple"


@register_discovery
class ODFDiscovery(MonoTemplateDiscovery):
    """ODF files discovery."""

    file_format = "odf"
    mask = (
        "*.sxw",
        "*.odt",
        "*.ods",
        "*.odp",
        "*.odg",
        "*.odc",
        "*.odf",
        "*.odi",
        "*.odm",
        "*.ott",
        "*.ots",
        "*.otp",
        "*.otg",
        "*.otc",
        "*.otf",
        "*.oti",
        "*.oth",
    )


@register_discovery
class XLSXDiscovery(CSVDiscovery):
    """Excel Open XML files discovery."""

    file_format = "xlsx"
    mask = "*.xlsx"

    def adjust_format(  # ruff: ignore[unused-self]
        self, candidate: DiscoveryCandidate
    ) -> None:
        """Keep Excel files on the Excel format."""
        return


@register_discovery
class INIDiscovery(BaseDiscovery):
    """INI files discovery."""

    file_format = "ini"
    mask = "*.ini"


@register_discovery
class InnoSetupDiscovery(BaseDiscovery):
    """InnoSetup files discovery."""

    file_format = "islu"
    mask = "*.islu"


@register_discovery
class TOMLDiscovery(BaseDiscovery):
    """TOML files discovery."""

    file_format = "toml"
    mask = "*.toml"
    _toml_budget: _TomlScanBudget | None = None

    def discover(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryResult]:
        """Share lexical work across TOML candidates in this run."""
        self._toml_budget = _TomlScanBudget()
        try:
            yield from super().discover(eager=eager, hint=hint)
        finally:
            self._toml_budget = None

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if "template" not in result:
            return

        path = next(self._result_paths(candidate), None)

        if path is None or not is_real_path(path):
            return

        if self._toml_budget is not None and not self._toml_budget.remaining:
            return
        sample = _new_format_sniff_budget(self).read(self.finder, path)
        if (
            sample is not None
            and sample[1]
            and _is_go_i18n_toml(_decode_content(sample[0]), self._toml_budget)
        ):
            result["file_format"] = "go-i18n-toml"


@register_discovery
class ARBDiscovery(BaseDiscovery):
    """ARB files discovery."""

    file_format = "arb"
    mask = "*.arb"

    def fill_in_new_base(self, result: ResultDict) -> None:
        """Extend the result for new_base and intermediate parameters."""
        super().fill_in_new_base(result)
        if "intermediate" not in result:
            # Flutter intermediate files
            intermediate = result["filemask"].replace("*", "messages")
            if self.finder.has_file(intermediate):
                result["intermediate"] = intermediate


@register_discovery
class RCDiscovery(MonoTemplateDiscovery):
    """RC files discovery."""

    file_format = "rc"
    mask = ("*.rc",)

    def get_language_aliases(self, language: str) -> list[str]:
        """Language code aliases."""
        if language == "en":
            return [language, "enu", "ENU"]
        return super().get_language_aliases(language)


@register_discovery
class TBXDiscovery(BaseDiscovery):
    """TBX files discovery."""

    file_format = "tbx"
    mask = "*.tbx"


@register_discovery
class MarkdownDiscovery(MonoTemplateDiscovery):
    """Markdown files discovery."""

    file_format = "markdown"
    mask = ("*.md", "*.markdown")


@register_discovery
class MDXDiscovery(MonoTemplateDiscovery):
    """MDX files discovery."""

    file_format = "mdx"
    mask = "*.mdx"


@register_discovery
class DokuWikiDiscovery(MonoTemplateDiscovery):
    """DokuWiki text files discovery."""

    file_format = "dokuwiki"
    mask = "*.dw"


@register_discovery
class MediaWikiDiscovery(MonoTemplateDiscovery):
    """MediaWiki text files discovery."""

    file_format = "mediawiki"
    mask = "*.mw"


@register_discovery
class AsciiDocDiscovery(MonoTemplateDiscovery):
    """AsciiDoc files discovery."""

    file_format = "asciidoc"
    mask = ("*.ad", "*.adoc", "*.asciidoc")


@register_discovery
class WXLDiscovery(MonoTemplateDiscovery):
    """WiX localization files discovery."""

    file_format = "wxl"
    mask = "*.wxl"


@register_discovery
class FormatJSDiscovery(BaseDiscovery):
    """Format.JS JSON files discovery."""

    file_format = "formatjs"

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        It is expected to contain duplicates.
        """
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r"en.json",
            ".*/extracted",
            candidate_names=("en.json",),
        ):
            mask = list(path.parts)
            mask[-1] = "*.json"
            mask[-2] = "lang"

            yield DiscoveryCandidate(
                {"filemask": "/".join(mask), "template": path.as_posix()}, [path]
            )


@register_discovery
class DTDDiscovery(BaseDiscovery):
    """DTD files discovery."""

    file_format = "dtd"
    mask = "*.dtd"


def _is_xwiki_translation_source(content: str, *, complete: bool) -> bool:
    """Identify a source document containing the XWiki translation class."""
    object_depth = 2
    class_depth = 3
    depth = 0
    source = False
    in_object = False
    class_name: list[str] | None = None
    translation = False

    def start(name: str, attributes: dict[str, str]) -> None:
        nonlocal depth, source, in_object, class_name
        depth += 1
        if depth == 1:
            source = (
                name == "xwikidoc"
                and "locale" in attributes
                and not attributes["locale"]
            )
        elif source and depth == object_depth:
            in_object = name == "object"
        elif in_object and depth == class_depth and name == "className":
            class_name = []

    def end(_name: str) -> None:
        nonlocal depth, class_name, translation
        if depth == class_depth and class_name is not None:
            translation |= (
                "".join(class_name).strip() == "XWiki.TranslationDocumentClass"
            )
            class_name = None
        depth -= 1

    def text(data: str) -> None:
        if class_name is not None:
            class_name.append(data)

    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.EntityDeclHandler = _deny_xml_entity
    try:
        parser.Parse(content, complete)
    except expat.ExpatError:
        return False
    return translation


@register_discovery
class FlatXMLDiscovery(MonoTemplateDiscovery):
    """Flat XML files discovery."""

    file_format = "flatxml"
    mask = "*.xml"
    requires_template = True

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """Include source-only XWiki translation documents."""
        candidates = super().get_masks(eager=eager, hint=hint)
        if eager:
            yield from candidates
            return

        seen: set[str] = set()
        for candidate in candidates:
            seen.add(candidate.result["filemask"])
            yield candidate

        for path in self.finder._filter_mask_records(  # ruff: ignore[private-member-access]
            ("*translations.xml",)
        ):
            template = path.as_posix()
            stem, extension = template.rsplit(".", 1)
            filemask = f"{stem}.*.{extension}"
            if filemask in seen or not is_real_path(path):
                continue
            if self._run_sniff_budget is not None and self._run_sniff_budget.exhausted:
                break
            sample = self._read_run_sniff_sample(path)
            if sample is not None and _is_xwiki_translation_source(
                _decode_sample_content(sample[0]), complete=sample[1]
            ):
                yield DiscoveryCandidate(
                    {
                        "filemask": filemask,
                        "template": template,
                        "file_format": "xwiki-page-properties",
                    },
                    [path],
                )

    def adjust_format(self, candidate: DiscoveryCandidate) -> None:
        """Override detected format, based on the file content."""
        result = candidate.result
        if result.get("file_format") == "xwiki-page-properties":
            return
        budget = _new_format_sniff_budget(self)
        for path in self._result_paths(candidate):
            if budget.exhausted:
                break
            sample = budget.read(self.finder, path)
            if sample is None:
                continue
            content = _decode_sample_content(sample[0])
            if "<xwikidoc" not in content:
                continue
            if (
                "XWiki.TranslationDocumentClass" in content
                or "<syntaxId>plain/" in content
            ):
                result["file_format"] = "xwiki-page-properties"
            else:
                result["file_format"] = "xwiki-fullpage"
            return


@register_discovery
class CatkeysDiscovery(BaseDiscovery):
    """Haiku catkeys files discovery."""

    file_format = "catkeys"
    mask = "*.catkeys"


@register_discovery
class CMPDiscovery(BaseDiscovery):
    """Compose Multiplatform Resource files discovery."""

    file_format = "cmp-resource"

    def get_masks(
        self, *, eager: bool = False, hint: str | None = None
    ) -> Generator[DiscoveryCandidate]:
        """
        Return all file masks found in the directory.

        It is expected to contain duplicates.
        """
        for path in self.finder._filter_file_records(  # ruff: ignore[private-member-access]
            r"(strings.*|.*strings)\.xml",
            ".*/values",
            candidate_suffixes=(".xml",),
        ):
            # Only match files in composeResources directories
            if "composeResources" not in path.as_posix():
                continue

            mask = list(path.parts)
            mask[-2] = "values-*"

            yield DiscoveryCandidate(
                {"filemask": "/".join(mask), "template": path.as_posix()}, [path]
            )


@register_discovery
class Mi18nDiscovery(BaseDiscovery):
    """@draggable/i18n lang files discovery."""

    file_format = "mi18n-lang"
    mask = "*.lang"
