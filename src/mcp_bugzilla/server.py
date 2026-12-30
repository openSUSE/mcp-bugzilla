"""
This is an MCP server for bugzilla which provides a few helpful
functions to assist the LLMs with required context

Author: Sai Karthik <kskarthik@disroot.org>
License: Apache 2.0
"""

import base64
import importlib.metadata
import os
import tempfile
from argparse import Namespace
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Literal, TypedDict

from fastmcp import FastMCP
from fastmcp.dependencies import CurrentHeaders, Depends
from fastmcp.exceptions import PromptError, ToolError

from .advanced_search_syntax import ADVANCED_SEARCH_SYNTAX_DOC
from .lib_bugzilla import Bugzilla
from .mcp_utils import (
    drop_search_keys,
    filter_by_flag,
    filter_exclude_substrings,
    filter_history_changes,
    filter_include_fields,
    filter_limit,
    is_textual,
    mcp_log,
    override_search_param,
    parse_search_query,
    safe_filename,
)
from .quicksearch_syntax import QUICKSEARCH_SYNTAX_DOC

# The FastMCP instance
mcp = FastMCP("Bugzilla")

# Global dict to hold command-line arguments, populated by main() in __init__.py
cli_args: Namespace = Namespace()

# CLI arguments that are safe to expose via mcp_server_info_resource.
# This is an allowlist on purpose: anything not listed here (API keys,
# exclusion rules, newly added options) is never returned to the client.
SAFE_SERVER_INFO_FIELDS: tuple[str, ...] = (
    "bugzilla_server",
    "host",
    "port",
    "transport",
    "read_only",
    "tool_search",
    "bugzilla_auth_mode",
    "mcp_auth_header",
    "download_dir",
)

# Global variable to hold the base_url, set by the start() function
base_url: str = ""

# Global variable for read-only mode
read_only: bool = False

# Directory where binary / oversized attachments are written by download_attachment,
# set by the start() function from --download-dir / BUGZILLA_DOWNLOAD_DIR.
download_dir: str = ""

# In "auto" delivery, attachments whose decoded size (in bytes) is at or below this
# limit are returned inline; anything larger (or any binary attachment) is written
# to disk. The check is on byte length, matching the reported ``size`` field.
MAX_INLINE_BYTES: int = 256 * 1024

# Hard ceiling for delivery="inline": refuse to force anything larger into the
# response (it would flood the conversation); the caller should save it instead.
MAX_FORCED_INLINE_BYTES: int = 1024 * 1024

# Dependency sentinels (B008: must not call Depends() in default arg position)
_current_headers = CurrentHeaders()


@asynccontextmanager
async def get_bz(headers: dict = _current_headers) -> Bugzilla:
    """Dependency to get the current Bugzilla client.

    For http transport, the API key is read per-request from the configured header
    (--mcp-auth-header / MCP_AUTH_HEADER); if absent, falls back to the static
    --bugzilla-api-key / BUGZILLA_API_KEY value.
    For stdio transport, there is no HTTP request scope, so the key comes only
    from --bugzilla-api-key / BUGZILLA_API_KEY captured at startup.
    If no non-empty key is found from any source, access is anonymous.
    """
    mcp_log.debug("api_key: Checking")

    transport = getattr(cli_args, "transport", "http")

    if transport == "stdio":
        # Static key only; anonymous if unset.
        api_key_value = getattr(cli_args, "bugzilla_api_key", None) or ""
    else:
        # Per-request header is the primary source for http transport if set.
        mcp_auth_header = getattr(cli_args, "mcp_auth_header", None)
        if mcp_auth_header:
            api_key_value = headers.get(mcp_auth_header.lower()) or ""
        else:
            api_key_value = ""
        # Fall back to the static key if the client did not send one.
        if not api_key_value:
            api_key_value = getattr(cli_args, "bugzilla_api_key", None) or ""

    if api_key_value:
        mcp_log.debug("api_key: Found")
    else:
        mcp_log.debug("api_key: Not provided — using anonymous access")

    use_bearer = getattr(cli_args, "bugzilla_auth_mode", "query") == "bearer"
    bz = Bugzilla(
        url=base_url,
        api_key=api_key_value,
        use_auth_header=use_bearer,
        exclude=getattr(cli_args, "exclude", None),
    )
    try:
        yield bz
    finally:
        await bz.close()


# Dependency sentinels (B008: must not call Depends() in default arg position)
_get_bz = Depends(get_bz)


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bug_info(
    bug_ids: list[int],
    include_fields: str | None = None,
    exclude_fields: str | None = None,
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Returns information for one or more Bugzilla bug IDs.

    By default every field is returned. For large or bulk fetches, use
    Bugzilla's native field selection (both are forwarded to Bug.get):

      include_fields  Comma-separated fields to return. Supports field groups
                      and the special values _default, _all, _extra. For the
                      leanest response request only scalar fields, e.g.
                      "id,status,resolution,summary". Note: requesting a user
                      field (assigned_to, creator, cc, qa_contact) also returns
                      its verbose *_detail object.
      exclude_fields  Comma-separated fields to drop. To remove a user-object
                      expansion, exclude BOTH the base field and its *_detail
                      together, e.g. "cc,cc_detail" -- excluding the *_detail
                      alone has no effect, because Bugzilla re-attaches it while
                      the base field is present.
    """

    mcp_log.info(
        f"[LLM-REQ] bug_info(ids={bug_ids}, include_fields={include_fields}, "
        f"exclude_fields={exclude_fields})"
    )

    if not bug_ids:
        raise ToolError("No bug IDs provided")

    try:
        result = await bz.bug_info(
            set(bug_ids), include_fields=include_fields, exclude_fields=exclude_fields
        )
        return result

    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bug info\nReason: {e}")


class ComponentDefaults(TypedDict):
    """A component's default assignee and QA contact.

    ``default_assignee`` / ``default_qa_contact`` are ``None`` both when the
    component has none set and when the API key cannot see them. Bugzilla
    reports an unset contact as an empty string; that is normalised to ``None``
    so the two cases read alike.
    """

    product: str
    component: str
    default_assignee: str | None
    default_qa_contact: str | None
    is_active: bool | None


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def get_component_defaults(
    component: str | None = None,
    product: str | None = None,
    bug_id: int | None = None,
    bz: Bugzilla = _get_bz,
) -> ComponentDefaults:
    """Look up a component's default assignee and QA contact.

    Bugzilla has no component endpoint, so the defaults come from the parent
    product. Pass ``product`` and ``component``, or a ``bug_id`` to resolve them
    from that bug; explicit values win. To reset a bug *to* these defaults, use
    ``update_bug_fields`` with ``reset_qa_contact`` / ``reset_assigned_to``.

    Args:
        component: Component name (resolved from bug_id if omitted)
        product: Product the component belongs to (resolved from bug_id if omitted)
        bug_id: Resolve product/component from this bug instead of passing them
    """
    mcp_log.info(
        f"[LLM-REQ] get_component_defaults(component={component!r}, "
        f"product={product!r}, bug_id={bug_id})"
    )

    try:
        resolved_from_bug = False
        if bug_id is not None and (not product or not component):
            envelope = await bz.bug_info({bug_id}, include_fields="product,component")
            bugs = envelope.get("bugs", [])
            if not bugs:
                raise ToolError(f"Bug {bug_id} not found")
            product = product or bugs[0].get("product")
            component = component or bugs[0].get("component")
            resolved_from_bug = True

        if not product:
            raise ToolError(
                f"Bug {bug_id} returned no product field"
                if resolved_from_bug
                else "Either `product` or `bug_id` must be supplied"
            )
        if not component:
            raise ToolError(
                f"Bug {bug_id} returned no component field; pass `component` explicitly"
                if resolved_from_bug
                else "Either `component` or `bug_id` must be supplied"
            )

        # The full product payload is ~10x larger and carries flag_types,
        # milestones and versions this tool never reads.
        envelope = await bz.get_product(
            product,
            include_fields=(
                "name,components.name,components.default_assigned_to,"
                "components.default_qa_contact,components.is_active"
            ),
        )
        products = envelope.get("products", [])
        if not products:
            raise ToolError(f"Product {product!r} not found")

        components = products[0].get("components", [])
        for comp in components:
            if comp.get("name") == component:
                return ComponentDefaults(
                    product=product,
                    component=component,
                    # Bugzilla's key is default_assigned_to, not default_assignee,
                    # and an unset contact comes back as "" rather than null.
                    default_assignee=comp.get("default_assigned_to") or None,
                    default_qa_contact=comp.get("default_qa_contact") or None,
                    is_active=comp.get("is_active"),
                )

        available = ", ".join(c.get("name", "?") for c in components)
        raise ToolError(
            f"Component {component!r} not found in product {product!r}. "
            f"Available components: {available}"
        )
    except ToolError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch component defaults\n{e}")


# Bugzilla has no default field set for products: without include_fields it returns
# everything, with full flag types repeated inside every component. This can
# overflow the model's context window, so some reasonable filtering should be applied.
PRODUCTS_DEFAULT_FIELDS = (
    "name,description,is_active,"
    "components.name,components.description,components.is_active"
)


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def get_products(
    type: str | list[str] = "accessible",
    names: list[str] | None = None,
    ids: list[int] | None = None,
    include_fields: str | None = PRODUCTS_DEFAULT_FIELDS,
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Returns products with their components and the descriptions of both.

    With no arguments, returns every product you can access. Inactive products
    and components are included: check ``is_active``.

    By default only names, descriptions and ``is_active`` are returned. Other
    fields depend on the Bugzilla installation: to see them, request ONE product
    with ``include_fields="_all"``, then ask for the fields you need by name.
    Use ``_all`` with caution: for all products the response can be very large,
    because it includes every version and milestone of each product, and the full
    flag types repeated inside each component.

    Args:
        type: "accessible" (default), "selectable" (you can search them) or
            "enterable" (you can file bugs in them), or a list of these
        names: Return only the products with these names. Bugzilla silently skips
            unknown and inaccessible ones
        ids: Same as names, but by product ID
        include_fields: Comma-separated fields to return. Use dotted names for
            nested fields, e.g. "name,components.name". The special value "_all"
            returns all the fields (see the caution above). Bugzilla silently
            ignores unknown fields
    """
    mcp_log.info(
        f"[LLM-REQ] get_products(type={type!r}, names={names}, ids={ids}, "
        f"include_fields={include_fields!r})"
    )

    try:
        return await bz.get_products(
            type=type, names=names, ids=ids, include_fields=include_fields
        )
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch products\nReason: {e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bug_history(
    bug_id: int,
    new_since: datetime | None = None,
    changed_fields: str | None = None,
    exclude_authors: str | None = None,
    limit: int | None = None,
    bz: Bugzilla = _get_bz,
) -> list[dict[str, Any]]:
    """Returns the history of a given bug.

    A bug's history is often dominated by low-signal churn (repeated bot
    edits, cc-list changes, flag flips). These SQL-like controls keep only
    the change events that matter:

      changed_fields   Comma-separated Bugzilla field names; keep only changes
                       to these fields, dropping events left with no matching
                       change -- e.g. "status,resolution,assigned_to" to see
                       only lifecycle changes and hide cc/summary/flag churn.
      exclude_authors  Comma-separated substrings; drop events whose author
                       matches any -- e.g. "upstream-release-monitoring" to
                       hide release-monitoring bot edits.
      limit            Return only the most recent N events (chronological
                       order is preserved).
      new_since        Only history newer than the given date.
    """

    mcp_log.info(
        f"[LLM-REQ] bug_history(bug_id={bug_id}, new_since={new_since}, "
        f"changed_fields={changed_fields}, exclude_authors={exclude_authors}, "
        f"limit={limit})"
    )

    try:
        history = await bz.bug_history(bug_id, new_since=new_since)

        history = filter_exclude_substrings(history, "who", exclude_authors)
        history = filter_history_changes(history, changed_fields)
        history = filter_limit(history, limit)

        mcp_log.info(f"[LLM-RES] Returning {len(history)} history items")
        return history
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bug history\nReason: {e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bug_comments(
    bug_id: int,
    include_private_comments: bool = False,
    new_since: datetime | None = None,
    include_fields: str
    | None = "count,id,creator,creation_time,text,attachment_id,is_private",
    exclude_creators: str | None = None,
    limit: int | None = None,
    bz: Bugzilla = _get_bz,
) -> list[dict[str, Any]]:
    """Returns the comments of a given bug.

    Comment threads on long-lived bugs can be very large (hundreds of automated
    comments), so this tool exposes SQL-like controls to return only what is
    needed and avoid flooding the context window:

      include_fields    Comma-separated field names to keep per comment
                        (default: count,id,creator,creation_time,text,attachment_id,is_private).
                        Pass None to return every field.
      exclude_creators  Comma-separated substrings; drop comments whose creator
                        matches any -- e.g. "upstream-release-monitoring" to hide
                        release-monitoring/scratch-build bot noise.
      limit             Return only the most recent N comments (chronological
                        order is preserved).
      new_since         Only comments newer than the given date.
      include_private_comments  MUST be set to True to retrieve private/internal comments (default: False).
    """

    mcp_log.info(
        f"[LLM-REQ] bug_comments(bug_id={bug_id}, "
        f"include_private_comments={include_private_comments}, new_since={new_since}, "
        f"include_fields={include_fields}, exclude_creators={exclude_creators}, "
        f"limit={limit})"
    )

    try:
        comments = await bz.bug_comments(bug_id, new_since=new_since)

        if not include_private_comments:
            comments = filter_by_flag(comments, "is_private", False)

        comments = filter_exclude_substrings(comments, "creator", exclude_creators)
        comments = filter_limit(comments, limit)
        comments = filter_include_fields(comments, include_fields)

        mcp_log.info(f"[LLM-RES] Returning {len(comments)} comments")
        return comments

    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bug comments\nReason: {e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def add_comment(
    bug_id: int, comment: str, is_private: bool = False, bz: Bugzilla = _get_bz
) -> dict[str, int]:
    """Add a comment to a bug. It can optionally be private. Returns the created comment id on success."""
    mcp_log.info(
        f"[LLM-REQ] add_comment(bug_id={bug_id}, comment='{comment}', is_private={is_private})"
    )
    try:
        result = await bz.add_comment(bug_id, comment, is_private)
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to create a comment\n{e}")


SEARCH_DEFAULT_FIELDS = (
    "id,product,component,assigned_to,status,resolution,summary,last_change_time"
)
SEARCH_DEFAULT_LIMIT = 50
QUICKSEARCH_DEFAULT_ORDER = "relevance"


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bugs_search(
    query: str | dict[str, str | int | list[str | int]],
    syntax: Literal["quick", "advanced"] = "quick",
    include_fields: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    order: str | None = None,
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Search bugs. `syntax` picks how `query` is read: "quick" (default) or "advanced".

    syntax="quick": `query` is a string in Bugzilla's Quicksearch syntax, e.g.
    `product:openSUSE status:NEW crash` (see `search_syntax_resource`).
    Without `order`, results are sorted by "relevance"; for pure field searches
    Bugzilla then sorts by bug ID ascending (oldest first), so pass
    `order="bug_id DESC"` when looking for recent bugs.

    syntax="advanced": `query` holds Bugzilla's advanced search parameters, as used
    by buglist.cgi. Use it when Quicksearch can't express the query: boolean charts,
    operators such as `isempty` or `changedafter`, exact matches on custom fields
    (`cf_*`), or a search the user copied from the Bugzilla web UI
    (see `search_syntax_resource`). `query` is either:
    - a query string from a buglist.cgi URL: the full URL or just the part after `?`,
      e.g. `product=openSUSE&bug_status=NEW&bug_status=CONFIRMED`
    - a dict of strings, integers or lists of them; a list repeats the key,
      e.g. `{"product": "openSUSE", "bug_status": ["NEW", "CONFIRMED"]}`

    Boolean charts use Bugzilla's internal field names (`short_desc`, `bug_status`,
    `creation_ts`, `delta_ts`, `cf_*`...): `fN` is the field, `oN` the operator and
    `vN` the value, numbered from 1. Charts are ANDed; `j_top=OR` ORs them instead.
    `fN=OP` ... `fM=CP` brackets the charts in between, `jN=OR` (on the OP chart)
    ORs them, and `nN=1` negates chart N. Examples:
    - custom field equals a value: `f1=cf_foo&o1=equals&v1=bar`
    - summary contains "crash" or "panic":
      `f1=short_desc&o1=substring&v1=crash&f2=short_desc&o2=substring&v2=panic&j_top=OR`
    - created in the last 7 days: `f1=creation_ts&o1=greaterthan&v1=-7d`

    In advanced syntax, `include_fields`, `limit`, `offset` and `order` override the
    same keys in `query`, and without `order` Bugzilla's default order applies.
    Credentials (`api_key`, `Bugzilla_login`...) and web-UI-only keys (`columnlist`,
    `ctype`...) in `query` are ignored.

    For both syntaxes: results are capped to `limit` bugs (default: 50); use `offset`
    for pagination. Without `include_fields`, only a subset of fields is returned;
    the user can query full details of each bug using the `bug_info` tool. `order`
    takes column names, e.g. "bug_id DESC" (newest first) or "changeddate DESC"
    (recently changed first).
    Returns the top-level bug data envelope containing the matched bugs.
    """

    mcp_log.info(
        f"[LLM-REQ] bugs_search(syntax='{syntax}', include_fields='{include_fields}', limit={limit}, offset={offset}, order='{order}')"
    )

    try:
        if syntax == "quick":
            if not isinstance(query, str):
                raise TypeError(
                    'Quicksearch takes a string query; use syntax="advanced" for a dict'
                )
            mcp_log.info(f"[LLM-REQ] bugs_search(query='{query}')")
            envelope = await bz.quicksearch(
                query,
                include_fields or SEARCH_DEFAULT_FIELDS,
                SEARCH_DEFAULT_LIMIT if limit is None else limit,
                offset or 0,
                order or QUICKSEARCH_DEFAULT_ORDER,
            )
            mcp_log.info("[LLM-RES] Returning quicksearch envelope")
            return envelope

        params = parse_search_query(query)
        params = override_search_param(
            params, "include_fields", include_fields, SEARCH_DEFAULT_FIELDS
        )
        params = override_search_param(params, "limit", limit, SEARCH_DEFAULT_LIMIT)
        params = override_search_param(params, "offset", offset)
        params = override_search_param(params, "order", order)
        # Dropped before logging: a pasted query may carry credentials
        params, _ = drop_search_keys(params)

        mcp_log.info(f"[LLM-REQ] bugs_search(params={params})")

        envelope = await bz.search(params)

        mcp_log.info("[LLM-RES] Returning search envelope")
        return envelope

    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Search failed: {e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def quicksearch_syntax_resource(bz: Bugzilla = _get_bz) -> str:
    """Access the documentation of the Bugzilla Quicksearch syntax. Use this to learn how to construct advanced search queries. Response is in Markdown."""

    mcp_log.info("[LLM-REQ] quicksearch_syntax_resource()")
    mcp_log.info(
        f"[LLM-RES] Returned {len(QUICKSEARCH_SYNTAX_DOC)} chars of documentation"
    )
    return QUICKSEARCH_SYNTAX_DOC


SEARCH_SYNTAX_GUIDE = """# Choosing a Search Syntax

`bugs_search` reads `query` in one of two syntaxes, picked by its `syntax` argument:
- `syntax="quick"` (default): Quicksearch, a search-box string such as
  `product:openSUSE status:NEW crash`. Use it for text search and simple field filters.
- `syntax="advanced"`: buglist.cgi parameters, as a query string, a pasted URL or a dict.
  Use it for boolean charts (AND/OR/NOT groups), operators such as `isempty` or
  `changedafter`, exact matches on custom fields (`cf_*`), and searches copied from the
  Bugzilla web UI.

Both references follow.
"""

SEARCH_SYNTAX_DOC = (
    f"{SEARCH_SYNTAX_GUIDE}\n{QUICKSEARCH_SYNTAX_DOC}\n{ADVANCED_SEARCH_SYNTAX_DOC}"
)


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def search_syntax_resource(bz: Bugzilla = _get_bz) -> str:
    """Access the documentation of both query syntaxes used by `bugs_search`: Quicksearch (syntax="quick") and advanced search (syntax="advanced"), with a guide to choosing between them. Use this to learn how to construct search queries. Response is in Markdown."""

    mcp_log.info("[LLM-REQ] search_syntax_resource()")
    mcp_log.info(f"[LLM-RES] Returned {len(SEARCH_SYNTAX_DOC)} chars of documentation")
    return SEARCH_SYNTAX_DOC


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bugzilla_version(bz: Bugzilla = _get_bz) -> str:
    """Returns the version of the Bugzilla server."""
    mcp_log.info("[LLM-REQ] bugzilla_version()")
    try:
        return await bz.server_version()
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bugzilla version\nReason: {e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bugzilla_extensions(bz: Bugzilla = _get_bz) -> dict[str, Any]:
    """Returns the extensions installed on the Bugzilla server."""
    mcp_log.info("[LLM-REQ] bugzilla_extensions()")
    try:
        return await bz.server_extensions()
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bugzilla extensions\nReason: {e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bugzilla_time(bz: Bugzilla = _get_bz) -> dict[str, Any]:
    """Returns the current time and timezone of the Bugzilla server."""
    mcp_log.info("[LLM-REQ] bugzilla_time()")
    try:
        return await bz.server_time()
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bugzilla time\nReason: {e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def bugzilla_parameters(
    names: list[str] | None = None, bz: Bugzilla = _get_bz
) -> dict[str, Any]:
    """Returns the configuration parameters of the Bugzilla server. Optionally filter by parameter names."""
    mcp_log.info(f"[LLM-REQ] bugzilla_parameters(names={names})")
    try:
        return await bz.server_parameters(names=names)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bugzilla parameters\nReason: {e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False}, tags={"read"})
def bug_url(bug_id: int) -> str:
    """Returns the web URL for a given bug."""
    mcp_log.info(f"[LLM-REQ] bug_url(bug_id={bug_id})")
    return f"{base_url}/show_bug.cgi?id={bug_id}"


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def mcp_server_info_resource(bz: Bugzilla = _get_bz) -> dict[str, Any]:
    """Returns the non-sensitive configuration and version of the current MCP server instance."""

    mcp_log.info("[LLM-REQ] mcp_server_info_resource()")

    args = vars(cli_args)
    info: dict[str, Any] = {
        key: args[key] for key in SAFE_SERVER_INFO_FIELDS if key in args
    }

    info["mcp_version"] = importlib.metadata.version("mcp-bugzilla")

    try:
        r = await bz.server_version()
        info["bugzilla_server_version"] = r
    except Exception as e:  # noqa: BLE001
        mcp_log.info(f"[LLM-RES]: {e}")

    return info


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
def get_current_headers_resource(headers: dict = _current_headers) -> dict[str, Any]:
    """Returns the headers being provided by the current http request"""
    mcp_log.info("[LLM-REQ] get_current_headers_resource()")
    return headers


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def summarize_bug_prompt(bug_id: int, bz: Bugzilla = _get_bz) -> str:
    """Returns a prompt containing all comments of a bug, which can be used to generate a summary."""

    mcp_log.info(f"[LLM-REQ] summarize_bug_prompt(bug_id={bug_id})")

    try:
        comments = await bz.bug_comments(bug_id)

        summary_prompt = f"""
    You are an expert in summarizing bugzilla comments.
    Rules to follow:
    - Summary must be well structured & eye catching
    - Mention usernames & dates wherever relevant.
    - date field must be in human readable format
    - Usernames must be bold italic (***username***) dates must be bold (**date**)

    Comments Data:
    {comments}
    """.strip()

        mcp_log.info(f"[LLM-RES] Generated prompt of length {len(summary_prompt)}")
        return summary_prompt

    except Exception as e:  # noqa: BLE001
        raise PromptError(f"Summarize Comments Failed\nReason: {e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def update_bug_status(
    bug_id: int,
    status: str,
    resolution: str | None = None,
    comment: str = "",
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Update the status of a bug. Optionally add a comment explaining the status change.

    Valid statuses are instance-specific. Common resolved states are CLOSED and
    RESOLVED (e.g. bugzilla.suse.com). Both require a resolution.

    Args:
        bug_id: Bug ID to update
        status: New status
        resolution: Resolution (required when status is CLOSED or RESOLVED)
        comment: Optional comment explaining the change
    """
    mcp_log.info(
        f"[LLM-REQ] update_bug_status(bug_id={bug_id}, status='{status}', resolution={resolution}, comment='{comment[:50] if comment else ''}...')"
    )

    resolved_states = ("CLOSED", "RESOLVED", "VERIFIED")

    updates = {"status": status}
    if resolution:
        updates["resolution"] = resolution
    elif status not in resolved_states:
        updates["resolution"] = ""  # Clear resolution when reopening

    # Validate: a resolved state requires a resolution
    if status in ("CLOSED", "RESOLVED") and not resolution:
        raise ToolError(
            f"Resolution is required when setting status to {status} (e.g., FIXED, WONTFIX, NOTABUG, DUPLICATE)"
        )

    try:
        result = await bz.update_bug(bug_id, updates, comment)
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to update bug status\n{e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def assign_bug(
    bug_id: int, assignee: str, comment: str = "", bz: Bugzilla = _get_bz
) -> dict[str, Any]:
    """Assign a bug to a user. Optionally add a comment.

    Args:
        bug_id: Bug ID to assign
        assignee: Email address of the assignee
        comment: Optional comment explaining the assignment
    """
    mcp_log.info(f"[LLM-REQ] assign_bug(bug_id={bug_id}, assignee='{assignee}')")
    try:
        result = await bz.update_bug(bug_id, {"assigned_to": assignee}, comment)
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to assign bug\n{e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def update_bug_fields(
    bug_id: int,
    priority: str | None = None,
    severity: str | None = None,
    resolution: str | None = None,
    custom_fields: dict[str, Any] | None = None,
    reset_qa_contact: bool = False,
    reset_assigned_to: bool = False,
    comment: str = "",
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Update various bug fields. All fields are optional.

    Args:
        bug_id: Bug ID to update
        priority: Priority (e.g., urgent, high, medium, low, unspecified)
        severity: Severity (e.g., urgent, high, medium, low, unspecified)
        resolution: Resolution (e.g., FIXED, WONTFIX, NOTABUG, DUPLICATE) - only for closed bugs
        custom_fields: Dict of custom fields e.g. {"cf_fixed_in": "1.2.3"}
        reset_qa_contact: Reset the QA contact to the component's default
        reset_assigned_to: Reset the assignee to the component's default
        comment: Optional comment explaining the changes
    """
    mcp_log.info(
        f"[LLM-REQ] update_bug_fields(bug_id={bug_id}, priority={priority}, severity={severity}, "
        f"resolution={resolution}, reset_qa_contact={reset_qa_contact}, reset_assigned_to={reset_assigned_to})"
    )

    updates = {}
    if priority:
        updates["priority"] = priority
    if severity:
        updates["severity"] = severity
    if resolution:
        updates["resolution"] = resolution
    if custom_fields:
        updates.update(custom_fields)
    if reset_qa_contact:
        updates["reset_qa_contact"] = True
    if reset_assigned_to:
        updates["reset_assigned_to"] = True

    if not updates:
        raise ToolError("At least one field must be specified")

    try:
        result = await bz.update_bug(bug_id, updates, comment)
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to update bug fields\n{e}")


@mcp.tool(
    tags={"write"},
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
)
async def update_bug_dependencies(
    bug_id: int,
    blocks_add: list[int] | None = None,
    blocks_remove: list[int] | None = None,
    depends_on_add: list[int] | None = None,
    depends_on_remove: list[int] | None = None,
    comment: str = "",
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Update bug dependency relationships (blocks/depends_on).

    Args:
        bug_id: Bug ID to update
        blocks_add: List of bug IDs this bug should block
        blocks_remove: List of bug IDs to remove from blocks
        depends_on_add: List of bug IDs this bug should depend on
        depends_on_remove: List of bug IDs to remove from depends_on
        comment: Optional comment explaining the changes
    """
    updates = {}
    if blocks_add or blocks_remove:
        updates["blocks"] = {}
        if blocks_add:
            updates["blocks"]["add"] = blocks_add
        if blocks_remove:
            updates["blocks"]["remove"] = blocks_remove
    if depends_on_add or depends_on_remove:
        updates["depends_on"] = {}
        if depends_on_add:
            updates["depends_on"]["add"] = depends_on_add
        if depends_on_remove:
            updates["depends_on"]["remove"] = depends_on_remove

    if not updates:
        raise ToolError("At least one dependency change must be specified")

    try:
        result = await bz.update_bug(bug_id, updates, comment)
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to update bug dependencies\n{e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def add_cc_to_bug(
    bug_id: int, cc_email: str, bz: Bugzilla = _get_bz
) -> dict[str, Any]:
    """Add an email address to the CC list of a bug.

    Args:
        bug_id: Bug ID
        cc_email: Email address to add to CC list
    """
    mcp_log.info(f"[LLM-REQ] add_cc_to_bug(bug_id={bug_id}, cc_email='{cc_email}')")
    try:
        result = await bz.update_bug(bug_id, {"cc": {"add": [cc_email]}}, "")
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to add CC\n{e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def mark_as_duplicate(
    bug_id: int, duplicate_of: int, comment: str = "", bz: Bugzilla = _get_bz
) -> dict[str, Any]:
    """Mark a bug as a duplicate of another bug and close it.

    Args:
        bug_id: Bug ID to mark as duplicate
        duplicate_of: Bug ID this is a duplicate of
        comment: Optional comment (default: auto-generated)
    """
    mcp_log.info(
        f"[LLM-REQ] mark_as_duplicate(bug_id={bug_id}, duplicate_of={duplicate_of})"
    )

    if not comment:
        comment = f"Marking as duplicate of bug {duplicate_of}"

    updates = {"status": "CLOSED", "resolution": "DUPLICATE", "dupe_of": duplicate_of}

    try:
        result = await bz.update_bug(bug_id, updates, comment)
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to mark as duplicate\n{e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def create_bug(
    product: str,
    component: str,
    summary: str,
    version: str,
    description: str,
    op_sys: str = "All",
    platform: str = "All",
    priority: str | None = None,
    severity: str | None = None,
    cc: list[str] | None = None,
    custom_fields: dict[str, Any] | None = None,
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Create a new bug. Returns the new bug id on success.

    Required fields: product, component, summary, version, description. Some
    Bugzilla instances mandate additional fields; the raw Bugzilla error is
    surfaced when that happens (inspect it and retry with the missing field).

    Args:
        product: Product the bug is filed against
        component: Component within the product
        summary: One-line bug summary
        version: Affected product version (e.g. "unspecified")
        description: Initial bug description (the first comment)
        op_sys: Operating system (default "All")
        platform: Hardware platform (default "All")
        priority: Optional priority (e.g. P1..P5 / high..low, instance-specific)
        severity: Optional severity (e.g. critical, normal, minor)
        cc: Optional list of email addresses to CC
        custom_fields: Optional dict of extra/custom fields, e.g. {"cf_foo": "bar"}
    """
    mcp_log.info(
        f"[LLM-REQ] create_bug(product={product!r}, component={component!r}, "
        f"summary={summary!r}, version={version!r})"
    )

    fields: dict[str, Any] = {
        "product": product,
        "component": component,
        "summary": summary,
        "version": version,
        "description": description,
        "op_sys": op_sys,
        "platform": platform,
    }
    if priority:
        fields["priority"] = priority
    if severity:
        fields["severity"] = severity
    if cc:
        fields["cc"] = cc
    if custom_fields:
        fields.update(custom_fields)

    try:
        return await bz.create_bug(fields)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to create bug\n{e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def add_attachment(
    bug_id: int,
    file_name: str,
    summary: str,
    data: str,
    content_type: str = "text/plain",
    is_patch: bool = False,
    is_private: bool = False,
    comment: str = "",
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Attach a file to a bug. Returns the created attachment id(s).

    Args:
        bug_id: Bug to attach the file to
        file_name: File name shown in Bugzilla
        summary: Short description of the attachment
        data: The attachment content. MUST be base64-encoded (binary-safe)!
        content_type: MIME type (ignored by Bugzilla when is_patch=True)
        is_patch: Mark the attachment as a patch
        is_private: Restrict the attachment to the insider group
        comment: Optional comment to add alongside the attachment
    """
    mcp_log.info(
        f"[LLM-REQ] add_attachment(bug_id={bug_id}, file_name={file_name!r}, "
        f"is_patch={is_patch}, is_private={is_private})"
    )

    payload: dict[str, Any] = {
        "ids": [bug_id],
        "file_name": file_name,
        "summary": summary,
        "data": data,
        "content_type": content_type,
        "is_patch": is_patch,
        "is_private": is_private,
    }
    if comment:
        payload["comment"] = comment

    try:
        return await bz.add_attachment(bug_id, payload)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to add attachment\n{e}")


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True}, tags={"read"})
async def list_attachments(
    bug_id: int,
    exclude_obsolete: bool = False,
    patches_only: bool = False,
    limit: int | None = None,
    bz: Bugzilla = _get_bz,
) -> list[dict[str, Any]]:
    """List a bug's attachments (metadata only; base64 contents excluded).

    Long-lived bugs accumulate many attachments (e.g. a patch re-attached on
    every version bump), so these filters keep only the relevant ones:

      exclude_obsolete  Drop attachments flagged obsolete (is_obsolete). Note:
                        some bots (e.g. release-monitoring) never set this
                        flag, so it only helps where obsolete is actually used.
      patches_only      Keep only attachments flagged as patches (is_patch).
      limit             Return only the most recent N attachments
                        (chronological order preserved).

    Use an attachment's id with download_attachment to fetch the file.
    """
    mcp_log.info(
        f"[LLM-REQ] list_attachments(bug_id={bug_id}, "
        f"exclude_obsolete={exclude_obsolete}, patches_only={patches_only}, "
        f"limit={limit})"
    )
    try:
        attachments = await bz.list_attachments(bug_id)

        if exclude_obsolete:
            attachments = filter_by_flag(attachments, "is_obsolete", False)

        if patches_only:
            attachments = filter_by_flag(attachments, "is_patch", True)

        attachments = filter_limit(attachments, limit)

        mcp_log.info(f"[LLM-RES] Returning {len(attachments)} attachments")
        return attachments
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to list attachments\nReason: {e}")


def _as_optional_bool(value: Any) -> bool | None:
    """Bugzilla returns flag fields as 0/1 ints; coerce to bool, preserve None."""
    return None if value is None else bool(value)


class _AttachmentMeta(TypedDict):
    """Metadata returned with every download_attachment result."""

    attachment_id: int
    file_name: str | None
    content_type: str
    size: int
    is_private: bool | None
    is_obsolete: bool | None


class TextAttachment(_AttachmentMeta):
    mode: Literal["text"]
    content: str


class Base64Attachment(_AttachmentMeta):
    mode: Literal["base64"]
    data_base64: str


class SavedAttachment(_AttachmentMeta):
    mode: Literal["saved"]
    path: str


# Discriminated union keyed on ``mode``; a type checker narrows on result["mode"].
DownloadResult = TextAttachment | Base64Attachment | SavedAttachment


@mcp.tool(
    annotations={"readOnlyHint": True, "openWorldHint": True},
    tags={"read"},
)
async def download_attachment(
    attachment_id: int,
    output_dir: str | None = None,
    delivery: Literal["auto", "inline", "save"] = "auto",
    include_private: bool = False,
    bz: Bugzilla = _get_bz,
) -> DownloadResult:
    """Download a single attachment by id. Discover ids with ``list_attachments``.

    The ``delivery`` argument controls how the content is returned:

    - ``"auto"`` (default): textual attachments (logs, patches, plain/xml/json, ...)
      up to 256 KiB are returned inline as decoded ``content``; binary attachments,
      or larger text, are written to disk and the absolute ``path`` is returned.
    - ``"inline"``: always return the content in the response — decoded ``content``
      for text, or base64 ``data_base64`` for binary (and for text whose bytes are
      not valid UTF-8). Refused above 1 MiB.
    - ``"save"``: always write the file to disk and return its ``path``.

    Args:
        attachment_id: The attachment id to download.
        output_dir: Directory to save the file in when it is written to disk.
            Defaults to the server's configured download directory
            (--download-dir / BUGZILLA_DOWNLOAD_DIR).
        delivery: One of "auto", "inline", "save" (see above).
        include_private: Private attachments are refused by default; pass True to
            download one (matching bug_comments' include_private_comments).

    Returns:
        Text inline: ``{"mode": "text", "content": <decoded text>, ...metadata}``.
        Binary inline: ``{"mode": "base64", "data_base64": <base64>, ...metadata}``.
        Saved to disk: ``{"mode": "saved", "path": <abspath>, ...metadata}``.
        The on-disk file is named ``<attachment_id>-<sanitized file_name>``.
    """
    mcp_log.info(
        f"[LLM-REQ] download_attachment(attachment_id={attachment_id}, delivery={delivery!r})"
    )
    try:
        att = await bz.get_attachment(attachment_id)
        if att.get("is_private") and not include_private:
            raise ToolError(
                f"Attachment {attachment_id} is private; "
                "pass include_private=True to download it."
            )
        b64 = att.get("data")
        if not b64:
            raise ToolError(
                f"Attachment {attachment_id} has no downloadable data "
                "(it may be private or restricted for your token)."
            )
        raw = base64.b64decode(b64)

        content_type = att.get("content_type", "")
        is_text = bool(is_textual(content_type) or att.get("is_patch"))
        meta: _AttachmentMeta = {
            "attachment_id": attachment_id,
            "file_name": att.get("file_name"),
            "content_type": content_type,
            "size": len(raw),
            "is_private": _as_optional_bool(att.get("is_private")),
            "is_obsolete": _as_optional_bool(att.get("is_obsolete")),
        }

        def _save() -> SavedAttachment:
            target = output_dir or download_dir
            try:
                os.makedirs(target, exist_ok=True)
                if not output_dir:
                    # The default download dir is a shared, predictable temp
                    # location; restrict it to the owner so private attachment
                    # contents aren't world-readable. chmod (not just makedirs
                    # mode) is needed to override umask and tighten an existing
                    # dir. An explicit output_dir keeps the caller's own perms.
                    os.chmod(target, 0o700)
            except OSError as e:
                raise ToolError(f"Cannot create download directory {target!r}: {e}")
            path = os.path.join(
                target,
                f"{attachment_id}-{safe_filename(att.get('file_name'), attachment_id)}",
            )
            try:
                with open(path, "wb") as f:
                    f.write(raw)
            except OSError as e:
                raise ToolError(
                    f"Failed to write attachment {attachment_id} to {path!r}: {e}"
                )
            abspath = os.path.abspath(path)
            mcp_log.info(f"[LLM-RES] attachment {attachment_id} saved to {abspath}")
            return {"mode": "saved", "path": abspath, **meta}

        def _inline() -> TextAttachment | Base64Attachment:
            if len(raw) > MAX_FORCED_INLINE_BYTES:
                raise ToolError(
                    f"Attachment {attachment_id} is {len(raw)} bytes, too large to "
                    f"return inline (limit {MAX_FORCED_INLINE_BYTES}). "
                    "Use delivery='save' or delivery='auto'."
                )
            if is_text:
                # A textual content_type (or is_patch flag) is only a hint; the
                # bytes may not actually be valid UTF-8. Decode strictly and fall
                # back to base64 rather than silently returning U+FFFD-corrupted
                # text marked as a successful "text" result.
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:
                    mcp_log.info(
                        f"[LLM-RES] attachment {attachment_id} is not valid UTF-8, "
                        "returned inline as base64"
                    )
                    return {"mode": "base64", "data_base64": b64, **meta}
                mcp_log.info(
                    f"[LLM-RES] attachment {attachment_id} returned inline as text"
                )
                return {"mode": "text", "content": content, **meta}
            mcp_log.info(
                f"[LLM-RES] attachment {attachment_id} returned inline as base64"
            )
            return {"mode": "base64", "data_base64": b64, **meta}

        if delivery == "save":
            return _save()
        if delivery == "inline":
            return _inline()
        if delivery == "auto":
            if is_text and len(raw) <= MAX_INLINE_BYTES:
                return _inline()
            return _save()
        # Unreachable while delivery is constrained by the Literal, but guard
        # explicitly so a newly-added mode fails loudly instead of falling through.
        raise ToolError(f"Unknown delivery mode: {delivery!r}")
    except ToolError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to download attachment {attachment_id}\nReason: {e}")


@mcp.tool(
    annotations={"readOnlyHint": True, "openWorldHint": True},
    tags={"read"},
)
async def get_bug_flags(bug_id: int, bz: Bugzilla = _get_bz) -> list[dict[str, Any]]:
    """List the flags currently set on a bug, with their instance ids.

    Returns each flag's id, name, status, setter, and requestee — the id is
    what update_bug_flag needs to change or clear a specific flag instance
    (e.g. to disambiguate when the same flag type is set for several requestees).
    """
    mcp_log.info(f"[LLM-REQ] get_bug_flags(bug_id={bug_id})")
    try:
        return await bz.bug_flags(bug_id)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to fetch bug flags\n{e}")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    tags={"write"},
)
async def update_bug_flag(
    bug_id: int,
    status: Literal["?", "+", "-", "X"],
    name: str | None = None,
    requestee: str | None = None,
    flag_id: int | None = None,
    comment: str = "",
    bz: Bugzilla = _get_bz,
) -> dict[str, Any]:
    """Set, grant, deny, or clear a flag on a bug (e.g. needinfo, blocker).

    A single flag type such as ``needinfo`` may exist several times on one bug
    (one per requestee), so Bugzilla has two modes and this tool mirrors them:

    - **Set a new flag** — pass ``name`` (and ``requestee`` for requestable
      flags like needinfo), e.g. name="needinfo", status="?",
      requestee="user@example.com".
    - **Change or clear an existing flag** — pass ``flag_id``, the flag
      *instance* id (not the type id). Get it by calling ``get_bug_flags``
      first and reading each flag's ``id``. Use status="X" to clear/remove it.

    Args:
        bug_id: Bug ID to update.
        status: "?" request, "+" grant, "-" deny, "X" clear/remove.
        name: Flag type name, when setting a new flag (e.g. "needinfo").
        requestee: Email of the person the flag is requested from (needinfo etc.).
        flag_id: Instance id of an existing flag, when changing or clearing it.
        comment: Optional comment to add with the change.
    """
    mcp_log.info(
        f"[LLM-REQ] update_bug_flag(bug_id={bug_id}, status='{status}', "
        f"name={name}, requestee={requestee}, flag_id={flag_id})"
    )

    if flag_id is None and name is None:
        raise ToolError(
            "Provide 'name' to set a new flag, or 'flag_id' to change/clear an "
            "existing one (call bug_info first to get the flag's id)."
        )
    if flag_id is not None and name is not None:
        raise ToolError(
            "Provide either 'name' (new flag) or 'flag_id' (existing flag), not both."
        )
    if name == "needinfo" and status == "?" and not requestee:
        raise ToolError(
            "Setting needinfo with status '?' requires a 'requestee' "
            "(the email of the person the info is requested from)."
        )

    flag: dict[str, Any] = {"status": status}
    if flag_id is not None:
        flag["id"] = flag_id
    else:
        flag["name"] = name
        if status != "X":
            flag["new"] = True
        if requestee:
            flag["requestee"] = requestee

    try:
        result = await bz.update_bug(bug_id, {"flags": [flag]}, comment)
        return result
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Failed to update bug flag\n{e}")


def disable_components_selectively():
    """
    Disables MCP components based on environment variables.
    Convention: MCP_BUGZILLA_DISABLED_METHODS=component1,component2
    """
    import os

    # Comma-separated list in MCP_BUGZILLA_DISABLED_METHODS
    disabled_list = os.getenv("MCP_BUGZILLA_DISABLED_METHODS", "").split(",")
    disabled_list = [d.strip().upper() for d in disabled_list if d.strip()]

    # Iterate over all registered components in the local provider
    for key, component in mcp.local_provider._components.items():
        name = getattr(component, "name", None)
        if not name:
            continue

        name_upper = name.upper()

        if name_upper in disabled_list:
            mcp_log.info(f"Disabling component {key} via MCP_BUGZILLA_DISABLED_METHODS")
            mcp.disable(keys={key})


def disable_write_components():
    """
    Disable all components which alter the state of bug
    Invoked when --read-only flag is set
    """
    if read_only:
        mcp_log.info("Disabling all components which can modify bugs")
        # disable all methods with write tags
        mcp.disable(tags={"write"})


def start():
    """
    Starts the FastMCP server for Bugzilla.
    """
    global base_url, read_only, download_dir
    base_url = cli_args.bugzilla_server
    read_only = getattr(cli_args, "read_only", False)
    download_dir = getattr(cli_args, "download_dir", None) or os.path.join(
        tempfile.gettempdir(), "mcp-bugzilla"
    )
    # Ensure base_url doesn't have trailing slash for consistency
    base_url = base_url.removesuffix("/")

    # Optionally enable BM25 search transform
    if getattr(cli_args, "tool_search", False):
        from fastmcp.server.transforms.search import BM25SearchTransform

        mcp.add_transform(BM25SearchTransform())
        mcp_log.info(
            "BM25 search transform enabled — tools collapsed into search_tools and call_tool"
        )

    # Seletively disable components before running the server
    disable_components_selectively()
    disable_write_components()

    transport = getattr(cli_args, "transport", "http")

    run_kwargs = {"show_banner": False, "transport": transport}

    if transport != "stdio":
        run_kwargs.update({"host": cli_args.host, "port": cli_args.port})
        mcp_log.info(f"Starting Bugzilla MCP server on {cli_args.host}:{cli_args.port}")
    else:
        mcp_log.info("Starting Bugzilla MCP server on stdio")

    mcp.run(**run_kwargs)
