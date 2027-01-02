Changelog
=========

3.13.0
------

* Released on 2nd January 2027.
* Recognize language codes with both a script and a region, including known
  numeric regions, in translation filenames.
* Detect XLIFF 2.0 and 2.1 from the root version attribute, including single
  quotes, without mistaking a translation tool's version for the file format.
* Recognize namespace-prefixed inline codes and standalone ``<ph>`` placeholders
  when detecting XLIFF 2 format variants.
* Skip Transifex resources whose ``source_file`` path contains a symbolic link.
* Limit Transifex configuration parsing to 32,768 lines per discovery run,
  including lines in rejected files.
* Limit Go-i18n TOML detection per file and across each discovery run.
  Files that exceed these limits retain the generic TOML format.
* Updated test tooling, CI actions, and pre-commit hooks.

3.12.0
------

* Released on 16th December 2026.
* Skip files and directories with a literal ``*`` in their names to prevent
  discovery from generating overlapping file masks.
* Discover source-only XWiki Java resource bundles and XWiki XML translation documents.
* Reserve charset detection for Java properties formats that use it, giving
  other candidates more opportunities for format detection.
* Report exhausted content-sampling allowances through
  ``DiscoveryResults.sniff_limit_reasons`` and warn on the command line.
* Confirm Qt Linguist XML during automatic ``.ts`` discovery to avoid reporting
  TypeScript sources as translation catalogs.
* Defer building wildcard path indexes until discovery needs them.
* Require ``weblate-language-data`` 2026.11.1 or newer.
* Updated test tooling, CI actions, and pre-commit hooks.

3.11.0
------

* Released on 23rd November 2026.
* The high-level discovery API and CLI reject source-language strings longer
  than 400 characters before scanning the repository, including with unlimited
  discovery budgets.
* Reduced Finder memory use in deep directory trees by sharing file ranges
  when indexing directory components for wildcard matching and retaining
  parsed directory paths only for directories with indexed files.
* Reduced Transifex configuration parsing memory by using compact dictionaries
  instead of section proxies. Resource-section processing follows the candidate
  budget, including sections that do not produce discovery results, and reports
  ``candidates`` truncation when the allowance is exceeded.
* Matched Transifex client configuration syntax, including quoted values,
  continuations, repeated-section merging, and value references. Malformed
  sections no longer prevent discovery from unrelated valid sections.
* Bounded Transifex value interpolation across all configuration files in a
  discovery run. Discovery preserves completed resources and reports
  ``transifex-interpolation`` when the allowance runs out.
* Documented the discovery threat model, what each budget counts, and how to
  interpret partial discovery results and CLI exit status.
* Updated test tooling, CI actions, and pre-commit hooks.

3.10.0
------

* Released on 11th November 2026.
* Reduced discovery memory by sharing path components and lowercase directory
  strings, removing unused indexes, and retaining compact file references
  throughout traversal, indexing, candidate processing, and new-base resolution.
* Backend candidate paths now use read-only path references, and undocumented
  lookup indexes are private. Public Finder methods continue to return paths.
* Sped up directory traversal by combining entry exclusion patterns into a
  single compiled matcher and checking excluded names without parsing full paths.
* Sped up discovery hint matching on long paths using literal substring
  searches instead of regular expressions.
* Rejected discovery hints longer than 400 characters in the high-level API and
  CLI before scanning files, including with unlimited discovery budgets.
* Standardized discovery masks and hints to use only ``*`` as a wildcard,
  treating question marks and brackets literally in filename selectors too.
* Fixed wildcard matching across directory separators to avoid missing files
  matched by discovery hints and file masks.
* ``Finder.filter_masks()`` now raises ``ValueError`` for patterns containing
  ``/`` instead of silently returning no matches. Use ``dirglob`` to filter
  directories or ``Finder.mask_matches()`` for relative-path masks.
* Fixed Transifex discovery incorrectly treating directories such as ``atx``
  as ``.tx`` configuration directories.
* Updated test tooling, CI actions, and pre-commit hooks.

3.9.2
-----

* Released on 3rd November 2026.
* Bound language-code checks while generating discovery file masks and report
  ``wildcard-checks`` truncation when the budget is reached.
* Bound aggregate collected path bytes before Finder builds its indexes,
  avoiding excessive memory use on repositories containing many long paths.
  Expose the budget as ``max_path_bytes`` and report ``path-bytes`` truncation.
* Updated type-checking tooling.

3.9.1
-----

* Released on 2nd November 2026.
* Bound aggregate content sniffing when discovery backends are used directly.
* Bounded regular expression matching and mock path length to avoid excessive
  CPU use on crafted directory trees.
* Bounded go-i18n TOML detection work on files with many special-free lines.
* Bound Ruby YAML format detection work on files with many lines.
* Bound CSV format detection work on files with many empty rows.
* Bound JSON format detection work on files with many nested dictionaries.
* Updated test tooling, CI actions, and pre-commit hooks.

3.9.0
-----

* Released on 20th October 2026.
* Bound Finder enumeration, indexing depth, and wildcard hint matching on
  crafted repositories; report partial discovery through limit reasons.
* Prefer known source templates and translations from the same discovered
  filemask when choosing files for new translations, avoiding unrelated Qt
  catalogs in shared directories.
* Fix template lookup in directories containing uppercase characters.
* Document the distinct roles of ``template`` and ``new_base`` in discovery
  results, including examples for Gettext, Qt, PHP, and Laravel.
* Updated test tooling, CI actions, and pre-commit hooks.

3.8.0
-----

* Released on 14th October 2026.
* Added configurable discovery budgets and ``--unlimited`` to the CLI and
  Python API. CLI truncation now prints a warning to stderr and exits with
  status 3; the high-level API reports structured status without emitting
  ``RuntimeWarning``.

* Bounded aggregate content sniffing across all candidates and discovery
  backends to avoid repeated CPU and I/O work on crafted repositories.
* Bounded path-derived mask generation and result growth to prevent excessive
  CPU and memory use on deeply nested crafted repositories.
* Bounded new-base ancestor resolution and exposed structured discovery limit
  status to API callers.
* Avoided excessive CPU use when detecting go-i18n TOML in files containing
  long lines or dense malformed syntax.
* Updated test tooling, CI actions, and pre-commit hooks.

3.7.1
-----

* Released on 8th October 2026.
* Hardened Qt Linguist version detection against XML entity expansion.
* Bounded aggregate Transifex configuration parsing to avoid excessive CPU
  usage on repositories containing many crafted ``.tx/config`` files.
* Verified support for Python 3.15.

3.7.0
-----

* Released on 8th October 2026.
* Tracked the files which generate discovery masks, avoiding repeated wildcard
  expansion during format and encoding detection. Custom discovery backends
  now yield ``DiscoveryCandidate`` objects from ``get_masks()``.
* Bounded wildcard candidate matching to limit CPU work on crafted file layouts.
* Updated type-checking tooling and CI actions.

3.6.1
-----

* Released on 6th October 2026.
* Bounded aggregate multi-file format detection work and avoided reading
  template-less JSON files twice.
* Skipped unreadable Transifex configurations in file-listing discovery to
  prevent them from aborting discovery.
* Avoided quadratic wildcard matching when inspecting discovered file groups.
* Updated test tooling, CI tooling, and pre-commit hooks.

3.6.0
-----

* Released on 2nd October 2026.
* Hardened encoding, YAML, TOML, CSV, and Transifex format detection against
  crafted inputs causing excessive CPU usage.
* Reported missing discovery directories as CLI usage errors instead of
  unhandled exceptions.
* Updated dependency requirements, test tooling, CI actions, and pre-commit
  hooks.

3.5.1
-----

* Released on 24th September 2026.
* Prevented crafted filenames containing backslashes from aborting discovery.
* Escaped non-printable characters in command-line results to prevent terminal
  control sequences and injected output lines.
* Prevented FIFOs from blocking discovery by skipping special files and
  validating opened files before reading them.
* Ignored discovery hints that do not match existing files.
* Fixed Ruby-YAML detection with non-string keys.
* Updated test tooling, CI actions, and pre-commit hooks.

3.5.0
-----

* Released on 16th September 2026.
* Changed XLIFF discovery results to use ``xliff`` and ``xliff2`` with the
  ``xliff_placeables`` file format parameter instead of ``plainxliff`` and
  ``xliff2-placeables`` format identifiers.
* Fixed discovery crashes on deeply nested repositories by avoiding recursive
  directory traversal.
* Limited encoding detection to bounded file samples to reduce memory usage.
* Expanded tests and enforced 100% line coverage.
* Updated test tooling, CI actions, and pre-commit hooks.

3.4.1
-----

* Released on 8th September 2026.
* Fixed eager discovery crashes on app store metadata and extensionless files.
* Limited CSV dialect sniffing input to avoid excessive processing time.
* Updated dependency requirements, test tooling, CI actions, and pre-commit
  hooks.
* Synced repository configuration with WeblateOrg/meta.

3.4.0
-----

* Released on 3rd August 2026.
* Added MDX format detection.
* Hardened Laravel plural detection against regular expression denial-of-service
  attacks.
* Updated dependency requirements, test tooling, CI actions, and pre-commit
  hooks.
* Synced repository configuration with WeblateOrg/meta.

3.3.1
-----

* Released on 28th July 2026.
* Hardened Qt Linguist and Transifex discovery against regular expression
  denial-of-service attacks.
* Fixed discovery crashes on malformed JSON and unreadable, invalid, or
  oversized Transifex configuration files.
* Updated dependency requirements and CI actions.

3.3.0
-----

* Released on 27th July 2026.
* Added content-based detection of legacy Qt Linguist TS 1.x files, including
  UTF-16 and UTF-32 encoded files.
* Improved new-base discovery performance by indexing candidates and avoiding
  quadratic lookups.
* Updated dependency requirements, test tooling, CI actions, and pre-commit
  hooks.
* Synced repository configuration with WeblateOrg/meta.

3.2.1
-----

* Released on 8th July 2026.
* Fixed TOML discovery to handle recursive parser failures without crashing.
* Updated dependency requirements, test tooling, CI actions, and pre-commit
  hooks.
* Synced repository configuration with WeblateOrg/meta.

3.2.0
-----

* Released on 25th June 2026.
* Switched release numbering to semver-style three-part versions.
* Improved discovery performance in large repositories by indexing candidate
  files before matching.
* Limited format sniffing and parser-based detection to bounded samples to avoid
  expensive full-file reads.
* Hardened JSON, YAML, TOML, XLIFF, PHP, and Android format detection against
  recursive, deeply nested, malformed, or oversized files.
* Rejected unsafe absolute, drive-prefixed, and parent-directory paths from
  Transifex ``.tx/config`` files.
* Excluded additional cache directories from discovery.
* Fixed discovery result metadata initialization and made discovery results
  unhashable.
* Updated dependency requirements, test tooling, CI actions, and pre-commit
  hooks.
* Added fuzz testing coverage for discovery file contents.

3.1
---

* Released on 12th May 2026.
* Improved Transifex PO handling to detect both bilingual and monolingual
  configurations.
* Improved matching accuracy for template-less and template-based file formats.
* Fixed encoding parameter names when content detection changes file formats.
* Synced discovery results with Weblate's ``language_regex`` field name.

3.0
---

* Released on 6th May 2026.
* Breaking change: updated file format parameters and encoding handling.
* Added discovery support for more Weblate file formats.
* Updated gotext JSON discovery to use Weblate's ``gotext`` format identifier.

2.24
----

* Released on 26th January 2026.
* Added support for DTD format files.
* Added support for FlatXML format files.
* Added support for Haiku OS catkeys format files.
* Added support for Compose Multiplatform resource files.
* Added support for mi18n-lang format files.
* Enhanced JSON discovery to detect go-i18n-json-v2, nextcloud-json, and resjson formats.
* Enhanced XLIFF discovery to detect XLIFF 2.0 and XLIFF 2.0 with placeables formats.
* Enhanced TOML discovery to detect go-i18n-toml format.
* Added tomli dependency for TOML parsing on Python < 3.11.
* Fixed handling of Windows-style paths in Transifex configuration files.

2.23
----

* Released on 31st July 2025.
* Automatically detect FormatJS files.
* Improved detection of Android strings.

2.22
----

* Released on 19th June 2025.
* Added ``--hint`` to the command line interface.
* Fixed false matches for appstore metadata with hint.

2.21
----

* Released on 19th June 2025.
* Ignore some metadata dirs.
* Several API cleanups.
* Fixed package publishing.

2.20
----

* Released on 13th March 2025.
* Added support for Markdown files.

2.19
----

* Released on 18th November 2024.
* Fixed crash on corrupt YAML files.

2.18
----

* Released on 13th November 2024.
* Fixed crash on corrupted Transifex configuration.
* Improved app store metadata detection.
* Improved template detection for text files.
* Improved detection of iOS translation files.
* Added type annotations.

2.17
----

* Released on 7th November 2024.
* Added support for Format.JS files.
* Offer bilingual configuration for CSV.

2.16
----

* Released on 20th December 2023.
* Fixed detection of UTF-16 Strings files.
* Fixed detection of files with some special chars.
* Added support for Mobile Kotlin resources.

2.15
----

* Released on 13th January 2023.
* Added support for gotext JSON.
* Added support for i18next JSON v4.
* REUSE 3.0 compliance.

2.14
----

* Released on 11th August 2022.
* Added detection of XLIFF format variants.
* Added support for TXT format.
* Added support for adding hint via API.

2.13
----

* Released on 17th May 2022.
* Dropped support for Python 3.6.
* Improved detection of PWG 5100.13 based strings files.
* Added support for ResourceDictionary format.

2.12
----

* Released on 25th February 2022.
* Use charset-normalizer for charset detection.
* Improved performance when scanning huge directories.

2.11
----

* Released on 17th January 2022.
* Exclude common virtualenv directories.
* Tested against Python 3.10.

2.10
----

* Released on 9th August 2021.
* Fixed detection of POT files in top level directory.
* Added support for detecting stringsdict files.

2.9
---

* Released on 29th January 2021.
* Fixed discovery execution in standalone environments.

2.8
---

* Released on 29th January 2021.
* Added detection of RC files.
* Added detection of TBX files.

2.7
---

* Released on 4th January 2021.
* Fixed support for CSV files.
* Added eager detection mode.
* Added type hints.

2.6
---

* Released on 26th November 2020.
* Added support for CSV files.
* Improved detection of PHP files.
* Removed filtering of test files.
* Finder now skips non accessible directories.

2.5
---

* Released on 4th November 2020.
* Improved POT detection in some cases.
* Tested with Python 3.9.

2.4
---

* Released on 19th October 2020.
* Fixed build of wheel packages.

2.3
---

* Released on 19th October 2020.
* New dependency on weblate-language-data module.
* Reduced amount of false positives on language codes inside a filename.
* Improved iOS strings encoding detection.
* Removed charamel dependency.

2.2
---

* Released on 15th September 2020.
* Added detection of Golang i18n json files.
* Added detection of TOML files.
* Improved charset detection by switching to charamel.
* Dropped support for Python 3.5.
* Added detection of ARB files.

2.1
---

* Released on 27th May 2020.
* Added discovery support for formats newly supported by Weblate (HTML,
  IDML, OpenDocument, InnoSetup and INI).

2.0
---

* Released on 14th April 2020.
* Dropped support for Python 2.
* Improved i18next detection.
* Improved detection of monolingual templates.

1.8
---

* Released on 5th March 2020.
* Fixed discovery of filenames with digits.
* Fixed crash on invalid YAML files.

1.7
---

* Released on 15th October 2019.
* Improved handling of invalid JSON files.
* Improved detection of flat JSON files.
* Improved compatibility with OSX.
* Improved detection of new base with gettext PO files.

1.6
---

* Released on 26th June 2019.
* Improved discovery of POT files.
* Added support for subtitle files supported in Weblate 3.7.
* Improved detection of actual JSON formats.
* Added support for detecting PHP files.
* Improved detection of YAML formats.

1.5
---

* Released on 29th May 2019.
* Various performance improvements.
* Added detection of Fluent translations.
* Improved detection of language code within filename.
* Added detection of YAML translations.

1.4
---

* Released on 29th April 2019.
* Improved detection in Perl code.
* Extended skip list for language codes.

1.3
---

* Released on 28th April 2019.
* Improved detection of nested language codes with country suffix.
* Improved processing of Transifex .tx/config files.
* Include discovery metadata in API results.
* Improve detection of files in source directory.

1.2
---

* Released on 17th April 2019.
* Fixed discovery of monolingual files in root.
* Improved detection of non language paths.

1.1
---

* Released on 20th March 2019.
* Improved detection of translation with full language code.
* Improved detection of language code in directory and file name.
* Improved detection of language code separated by full stop.
* Added detection for app store metadata files.
* Added detection for JSON files.
* Ignore symlinks during discovery.
* Improved detection of matching pot files in several corner cases.
* Improved detection of monolingual Gettext.

1.0
---

* Released on 22nd January 2019.
* Discover Joomla INI files.

0.3
---

* Released on 6th December 2018.
* Code restructuring.
* Better handling of multiple language codes in path.
* Extended test cases.

0.2
---

* Released on 30th November 2018.
* Added detection for monolingual Gettext, XLIFF and web extension.
* Detect new base for Gettext and Qt TS.
* Detect encoding of properties files.
* Automatically import Transifex configuration.

0.1
---

* Released on 19th October 2018.
* Initial release.
