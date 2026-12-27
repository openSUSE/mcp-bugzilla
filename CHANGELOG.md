# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),

## [Unreleased]

### Added
- `bug_comments` accepts a list of bug IDs and fetches their comments in one Bugzilla request (per 100 bugs), returning `[{"bug_id": ..., "comments": [...]}, ...]`. `include_private_comments`, `include_fields`, `exclude_creators` and `limit` apply to each bug separately. Any excluded, missing or inaccessible bug fails the whole call, with a hint on finding the valid IDs using `bugs_search`. Calls with a single ID work as before. Backed by a new `Bugzilla.bugs_comments` client method.

## [v0.23.0] - 2026-12-16

### Added
- `bugs_search` tool: searches bugs using either Bugzilla's Quicksearch syntax (the default, `syntax="quick"`) or its advanced search parameters as used by `buglist.cgi` (`syntax="advanced"`). `query` accepts a query string, a pasted `buglist.cgi` URL, or a dict of parameters (lists repeat keys), with `include_fields`, `limit`, `offset` and `order` controls. Credentials and web-UI-only keys in `query` are ignored, so a pasted URL can't override the server's API key. Backed by a new `Bugzilla.search` client method (`GET /rest/bug`).
- `search_syntax_resource`: returns Markdown documentation for both `bugs_search` query syntaxes — a guide for choosing between them, the quicksearch reference, and the advanced search reference (field parameters, boolean charts, operators, date formats).
- `--exclude FIELD=VALUE` / `BUGZILLA_EXCLUDE` hides bugs from all tools, e.g. `--exclude summary=EMBARGOED`. FIELD is any searchable bug field of the REST API; repeat the option to narrow the match (a bug is hidden only if it matches all rules). Matching is evaluated by Bugzilla itself, so excluded bug content never reaches the MCP client.

### Removed
- `bugs_quicksearch` tool, superseded by `bugs_search`, which uses the same Quicksearch syntax by default (`syntax="quick"`). Use `bugs_search` with a quicksearch query string instead.

### Fixed
- `update_bug_flag` now sets the `new` flag parameter when updating a flag by name (fixes #164), so Bugzilla accepts flag requests identified by name instead of by ID.
- `mcp_server_info_resource` now returns only an allowlisted set of fields, preventing configuration variables like `bugzilla_api_key` from being exposed to MCP clients.
- `bugs_search` request logging: the raw query is logged only for the quicksearch path; the advanced path logs sanitized parameters, so credentials (e.g. `api_key`) from a pasted `buglist.cgi` URL never reach the logs.

### Chore
- Bump `fastmcp` from 4.1.4 to 4.2.9.
- Bump `pytest-asyncio` from 1.4.1 to 1.5.0.
- Bump `dnspython` from 2.9.0 to 2.9.2.
- Bump `opentelemetry-api` from 1.45.1 to 1.45.2.

## [v0.22.0] - 2026-11-05

### Added
- Sort order parameter (`order`) in `bugs_quicksearch` tool and `Bugzilla.quicksearch` method (defaulting to `"relevance"`). Allows sorting results by `"bug_id DESC"` (newest bugs first), `"changeddate DESC"`, etc., preventing issues where field-only queries sorted by oldest bugs first within the default 50-bug limit.
- Dedicated tools for Bugzilla server metadata to replace monolithic `bugzilla_server_info`, isolating endpoint failures and reducing token overhead:
  - `bugzilla_version`: fetches Bugzilla server version.
  - `bugzilla_extensions`: fetches installed extensions.
  - `bugzilla_time`: fetches server time and timezone.
  - `bugzilla_parameters`: fetches server configuration parameters, with optional parameter name filtering (`names`).

### Fixed
- `quicksearch_syntax_resource` now returns a bundled, concise Markdown reference for Bugzilla Quicksearch syntax directly from the package instead of fetching HTML, preventing failures on bot-protected instances (e.g., Anubis challenge) and saving context tokens.

### Changed
- Replaced composite `Bugzilla.bugzilla_info` client method with dedicated endpoint methods (`server_version`, `server_extensions`, `server_time`, `server_parameters`).

### Chore
- Bump `fastmcp` from 4.0.3 to 4.1.4.
- Bump `pytest` from 9.1.1 to 9.2.0 and `pytest-asyncio` from 1.4.0 to 1.4.1.
- Update `uv-build` dependency requirement.

## [v0.21.0] - 2026-09-15

### Fixed
- `Bugzilla._request` now surfaces Bugzilla's own error messages (e.g., "changedafter is not a valid field name") to callers via `BugzillaAPIError`/`BugzillaResponseError` instead of generic `httpx.HTTPStatusError` text. Collapses thirteen duplicated try/except blocks. Raw httpx error messages (which embed the full URL with API key) are no longer forwarded to callers.
- Generic `httpx` exceptions are no longer chained (`from None`) in error paths, preventing the full request URL from leaking into tracebacks.

### Changed
- Standardized parameter names to `bug_id` (from `id`) in `bug_history`, `bug_comments`, and `summarize_bug_prompt` for consistency.
- `bug_info`'s `bug_ids` parameter type changed from `set[int]` to `list[int]` for better JSON schema compatibility.
- Data filtering logic consolidated from `server.py` into `mcp_utils.py`.
- `is_private` field now exposed in `bug_comments` output.
- `add_comment` tool annotation `destructiveHint` changed from `True` to `False` for consistency with other append-only write tools.
- Docstrings refined across multiple tools for clarity and consistent capitalization.

### Chore
- Bump `fastmcp` from 3.4.7 to 4.0.3

## [v0.20.0] - 2026-08-17

### Added
- Added `--tool-search` flag to enable progressive tool discovery. This reduces context overhead when many tools are available by letting the LLM discover and chain tools on demand. Can also enable via MCP_TOOL_SEARCH env var support
- `update_bug_fields` gains `reset_qa_contact` and `reset_assigned_to` flags. These map to Bugzilla's native `Bug.update` booleans, so the default is resolved server-side rather than written back by the client.
- New read-only `get_component_defaults` tool returns a component's default assignee and QA contact. Bugzilla has no component endpoint, so the defaults are read from the parent product (new `Bugzilla.get_product` helper). Takes an explicit `product`/`component`, or a `bug_id` to resolve them from a bug.

## [v0.19.0] - 2026-08-11

### Added
- `get_bug_flags` tool and `Bugzilla.bug_flags()` — list a bug's flags with their instance ids (flags are requested explicitly via `include_fields`, since some instances omit them from the default bug view).
- `update_bug_flag` tool — set, grant, deny, or clear a bug flag (e.g. `needinfo`, `blocker`), by name+requestee or by flag instance id.
- `bug_comments` gained SQL-like output controls to avoid flooding the context on large threads: `include_fields` (per-comment field projection, lean default), `exclude_creators` (drop comments by creator substring, e.g. bot noise), and `limit` (most recent N). Note: the `include_fields` default now returns a lean field set; pass `include_fields=None` for the full objects.
- `bug_history` gained SQL-like output controls to cut low-signal churn (bot edits, cc/flag/summary changes): `changed_fields` (keep only changes to the named fields, dropping events left with no match), `exclude_authors` (drop events by author substring), and `limit` (most recent N). `exclude_authors` and `limit` are client-side conveniences with no server-side Bugzilla equivalent; `new_since` remains a native Bugzilla parameter.
- `bug_info` gained native Bugzilla field selection: `include_fields` and `exclude_fields` (comma-separated), forwarded unchanged to the `Bug.get` API. Lets bulk and large fetches keep only the fields needed (e.g. `include_fields="id,status,resolution,summary"`). Both are native Bugzilla parameters; default behaviour (all fields) is unchanged.
- `list_attachments` gained filters to cut noise on bugs with many attachments: `exclude_obsolete` (drop obsolete attachments), `patches_only` (keep only patches), and `limit` (most recent N). All are client-side; there is no native Bugzilla equivalent.

### Fixed
- Surface non-JSON Bugzilla API responses: when something in front of Bugzilla (proxy, WAF, CDN) returns HTML or another non-JSON content type, the error message now includes the HTTP status, content type, and a snippet of the body instead of a cryptic `JSONDecodeError`.
- Coerce Bugzilla integer `is_private`/`is_obsolete` flags (0/1) to proper booleans in `download_attachment` results, fixing a FastMCP schema validation error.

### Changed
- Refactored `Bugzilla` client class and `BugzillaAPIError` out of `mcp_utils.py` into a new `lib_bugzilla.py` module for better separation of concerns. `mcp_utils.py` now only contains logging and general utilities, with lazy re-exports for backward compatibility.

### Chore
- Bump `fastmcp` from 3.4.5 to 3.4.6
- Bump `cryptography` (indirect) from 48.0.1 to 50.0.0
- Update `uv-build` requirement to permit latest version

### CI
- Change Dependabot PR merge method to squash

### Documentation
- Correct phantom `make_bugzilla_request` reference in AGENTS.md — the helper does not exist; updated guide to describe the actual pattern (methods on the `Bugzilla` client class).

## [v0.18.0] - 2026-07-31

This release is same as previous one but bumped due to premature pypi release 

### Added
- Anonymous access — the server now works without any Bugzilla API key (no credentials sent to Bugzilla)
- Docker image now available from openSUSE registry. Check readme for instructions

### Changed
- CLI refactored for clarity: `--api-key-header` → `--mcp-auth-header`, `--api-key` → `--bugzilla-api-key`, `--use-auth-header` → `--bugzilla-auth-mode bearer`.  Old flags still work but log a deprecation warning.
- `bugs_quicksearch` tool: removed `status` field from the tool signature

### Fixed
- Handle empty status, missing bug IDs, and uninitialized `cli_args` in various code paths
- Fix all ruff format / lint errors

### Chore
- Bump `mcp` 1.26.0 → 1.28.1
- Bump `fastmcp` 3.4.2 → 3.4.5
- Bump `httpx-retries` 0.5.0 → 0.6.0

### CI
- Bump ruff lint action
- Fix auto-merge failure for dependabot PRs

## [v0.17.0] - 2026-07-27

### Added
- Anonymous access — the server now works without any Bugzilla API key (no credentials sent to Bugzilla)

### Changed
- CLI refactored for clarity: `--api-key-header` → `--mcp-auth-header`, `--api-key` → `--bugzilla-api-key`, `--use-auth-header` → `--bugzilla-auth-mode bearer`.  Old flags still work but log a deprecation warning.
- `bugs_quicksearch` tool: removed `status` field from the tool signature

### Fixed
- Handle empty status, missing bug IDs, and uninitialized `cli_args` in various code paths

### Chore
- Bump `mcp` 1.26.0 → 1.28.1
- Bump `fastmcp` 3.4.2 → 3.4.4
- Bump `httpx-retries` 0.5.0 → 0.6.0

### CI
- Fix auto-merge failure for dependabot PRs

## [v0.16.0] - 2026-07-02

### Added
- `download_attachment` tool: download Bugzilla attachments with configurable delivery modes:
  - `auto`: inline small text files, save larger/binary files to disk
  - `inline`: always return base64-encoded content
  - `save`: always save to disk (with safe filename and restricted permissions)
- Support for `include_private` parameter to allow downloading private attachments
- Comprehensive error handling for attachment download failures

### Fixed
- Surface Bugzilla API error message/code on 4xx responses (e.g., validation rejection on HTTP 404) by raising `BugzillaAPIError` instead of generic HTTP status text.
- Reject attachment download when Bugzilla returns no data
- Return base64 for text attachments that aren't valid UTF-8
- Restrict download directory permissions to owner (0o700)

### Changed
- Require resolution when setting status to `RESOLVED` as well as `CLOSED` in `update_bug_status`.
- Lower inline attachment delivery ceiling from 10 MiB to 1 MiB

### Deprecated
- Docker/Podman installation is no longer supported. Use PyPI installation (`uvx mcp-bugzilla`) or install from source instead.

### Documentation
- Document `include_private` parameter for attachment downloads
- Clarify byte-based inline limit and saved-file naming conventions
- Document UTF-8 fallback and default directory permissions
- Remove Docker/Podman installation documentation

## [v0.15.1] - 2026-06-22
- Fix incorrect PyPi publishing

## [v0.15.0] - 2026-06-22

### Added
- `create_bug` tool: file a new bug (product, component, summary, version,
  description required; optional op_sys, platform, priority, severity, cc,
  custom_fields). Returns the new bug id; the raw Bugzilla error is surfaced when
  an instance mandates extra fields.
- `add_attachment` tool: attach a (base64-encoded) file to a bug, with
  content_type / is_patch / is_private / optional comment. Returns the created
  attachment id(s).

  Both are tagged `write`, so `--read-only` and
  `MCP_BUGZILLA_DISABLED_METHODS` gate them like the other mutating tools.

### Chore
- Bump cryptography from 46.0.7 to 48.0.1
- Bump starlette from 1.0.1 to 1.3.1
- Bump python-multipart from 0.0.27 to 0.0.31
- Bump pyjwt from 2.12.0 to 2.13.0
- Bump pydantic-settings from 2.12.0 to 2.14.2
- Bump pytest from 9.0.3 to 9.1.0

### Changed
- Update `AGENTS.md` with project development guidelines

## [v0.14.0] - 2026-06-08

### Added
- add stdio transport (`--transport stdio`, `BUGZILLA_API_KEY` / `--api-key` for auth)
- warn at startup when `--api-key` / `BUGZILLA_API_KEY` is set with `--transport http` (the key is ignored in http mode; clients send it per-request)
- remove uv from dev dependencies (redundant)

### Fixed
- Upgrade GitHub Actions and improve test job configuration
- set minimum python version only instead of pinning
- rename CI job to fit the action


## [v0.13.1] - 2026-06-01

### Fixed
- Upgrade GitHub Actions and improve test job configuration
- set minimum python version only instead of pinning
- rename CI job to fit the action

## [v0.13.0] - 2026-05-31

### Added
- add `update_bug_dependencies` tool for blocks/depends_on management
- add custom field support to `update_bug_fields`
- add MCP tool annotations and read/write tags
- publishing to PyPi

### Chore
- Bump fastmcp from 3.2.0 to 3.3.1
- Bump uv from 0.11.6 to 0.11.16
- Bump httpx-retries from 0.4.6 to 0.5.0
- Bump authlib from 1.6.9 to 1.6.12
- Bump python-multipart from 0.0.22 to 0.0.27
- Bump pytest from 9.0.2 to 9.0.3
- Bump respx from 0.22.0 to 0.23.1
- Bump python-dotenv from 1.2.1 to 1.2.2
- Bump urllib3 from 2.6.3 to 2.7.0
- Bump idna from 3.11 to 3.15

## [v0.12.1] - 2026-04-13

### Added
- add `AGENTS.md`

### Fixed
- Clear resolution when reopening bugs from CLOSED/VERIFIED status.

### Chore
- Bump fastmcp from 3.1.1 to 3.2.0
- Bump uv from 0.11.0 to 0.11.6
- Bump cryptography from 46.0.6 to 46.0.7
- Bump pygments from 2.19.2 to 2.20.0

## [v0.12.0] - 2026-03-30

### Added
- `bugzilla_server_info` tool providing comprehensive Bugzilla server details, replacing the `server_url_resource` tool.
- `bug_history` tool to retrieve the change history of a bug.
- `MCP_READ_ONLY` environment variable support for read-only mode.
- `bug_info` now accepts multiple bug IDs (as a set) in a single call.
- `quicksearch` now returns the full response envelope.

### Fixed
- `bug_info` working on a single bug restored.
- Fastmcp banner no longer shown at startup.

### Chore
- Refactor `bug_info` methods and tests to accept a set of bug IDs instead of a list.
- Bump cryptography from 46.0.5 to 46.0.6
- Bump requests from 2.32.5 to 2.33.0
- Bump uv from 0.10.11 to 0.11.0
- Update uv-build requirement

## [v0.11.0]- 2026-03-18

### Added
- `mcp_server_info_resource` now also returns bugzilla server's version
- Add `new_since` parameter to `bug_comments` to filter results by date.
- Add comprehensive write operations to Bugzilla MCP. This fills a significant gap in the original implementation, which only supported `add_comment` for write operations. These additions enable full bug lifecycle management through the MCP interface. New tools added include:
  - `update_bug_status`: Change bug status with proper validation (requires resolution when closing bugs)
  - `assign_bug`: Assign bugs to users with optional comment
  - `update_bug_fields`: Modify priority, severity, and resolution
  - `add_cc_to_bug`: Add email addresses to CC list
  - `mark_as_duplicate`: Properly close bugs as duplicates with both status, resolution, and dupe_of fields
  - Add `--read-only` CLI flag to disable tools which can modify status of a bug

### Fixed
- Add missing CLI flag `--use-auth-header`

### Chore
- Bump fastmcp from 3.1.0 to 3.1.1
- Bump uv from 0.10.9 to 0.10.11
- Bump authlib from 1.6.7 to 1.6.9
- Bump pyjwt from 2.11.0 to 2.12.0
- Bump uv from 0.10.7 to 0.10.9
- Bump authlib from 1.6.6 to 1.6.7
- Added tests for new methods

## [v0.10.0] - 2026-03-03

### Added
- Some Bugzilla instances require `Authorization: Bearer` header instead of api_key query parameters. Add CLI flag to support both methods while maintaining backward compatibility. [#14](https://github.com/openSUSE/mcp-bugzilla/pull/14)

- Selectively disable some tools via env `MCP_BUGZILLA_DISABLED_METHODS`. [#13](https://github.com/openSUSE/mcp-bugzilla/pull/13)

### Changed
- All existing resources are converted as tools & renamed for wider mcp client compatibility [#13](https://github.com/openSUSE/mcp-bugzilla/pull/13)

- Container process now runs with a lower user permission for improved security

- Update dependencies

Please refer the README for more info & examples

## [v0.9.0] - 2026-02-05

### Changed
- bugs_quicksearch enhanced
- test and README files reviewed
- change CMD to ENTRYPOINT in Dockerfile

### Fixed
- fixed bug in learn_quicksearch_syntax

## [v0.8.0] - 2026-01-06

### Added

* handle api response failures using `httpx-retries` library 

Several New Improvements by [@SanthoshSiddegowda](https://github.com/SanthoshSiddegowda)
  *   **Async Refactor**: Switched from synchronous `httpx` logic to `httpx.AsyncClient` across `mcp_utils.py` and `server.py`. All MCP tools (`bug_info`, `bug_comments`, etc.) are now `async` functions, allowing for non-blocking concurrent request handling.
  *   **Thread-Safety**: Introduced `contextvars` to manage the `Bugzilla` client instance per request context. This ensures that the server is safe for concurrent use and prevents race conditions with API keys or session state.
  *   **Resource Management**: Implemented proper cleanup logic in the middleware to ensure the HTTP client is closed after every request.
  *   **Unit Tests**: Added a new test suite in `tests/test_lib_bugzilla.py` covering core functionalities (`bug_info`, `bug_comments`, `add_comment`, `quicksearch`).
  *   **Mocking**: Utilized `respx` to mock external Bugzilla API calls, ensuring tests are fast and deterministic without requiring a live server.
  *   **CI/CD**: Added a GitHub Actions workflow (`.github/workflows/tests.yml`) to automatically run tests on every push and pull request.
  *   **Status Badge**: Added a \"Tests\" workflow status badge to the `README.md`.
  *   **Dependencies**: Updated `pyproject.toml` to include `pytest`, `pytest-asyncio`, and `respx` as development dependencies.
