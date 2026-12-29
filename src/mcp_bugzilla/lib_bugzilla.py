"""Async Bugzilla REST API client.

Moved from mcp_utils.py for better modularity.
"""

from datetime import datetime
from typing import Any

import httpx
from httpx_retries import RetryTransport

from .mcp_utils import drop_search_keys, mcp_log

# Bugs per comments request; every ID goes in the URL, so keep it short.
COMMENTS_BATCH_SIZE = 100


class BugzillaAPIError(Exception):
    """Bugzilla REST API error with code and message."""

    def __init__(self, status_code: int, error: dict[str, Any]):
        self.status_code = status_code
        self.code = error.get("code")
        self.message = error.get("message", "Unknown error")
        super().__init__(
            f"Bugzilla API error {self.code} (HTTP {status_code}): {self.message}"
        )


class BugzillaResponseError(Exception):
    """The response body was not JSON."""

    def __init__(self, response: httpx.Response):
        self.status_code = response.status_code
        self.content_type = response.headers.get("content-type", "unknown")
        self.body = " ".join(response.text.split())[:200]
        # The api_key rides in the query string; keep it out of the message.
        url = response.request.url.copy_remove_param("api_key")
        super().__init__(
            f"Bugzilla returned a non-JSON response from {url} "
            f"(HTTP {self.status_code}, content-type {self.content_type!r}, "
            f"{len(response.content)} bytes): {self.body!r}"
        )


def _json_or_raise(response: httpx.Response) -> Any:
    """Parse a JSON response, or raise showing what came back instead.

    A proxy or bot check in front of Bugzilla can answer 200 with HTML. On its
    own that only reports "line 1 column 1 (char 0)", which says nothing about
    who replied.
    """
    try:
        return response.json()
    except ValueError as e:
        error = BugzillaResponseError(response)
        mcp_log.error(f"[BZ-RES] {error}")
        raise error from e


def _bugzilla_error_body(response: httpx.Response) -> dict[str, Any] | None:
    """Parse Bugzilla error from response body, if present."""
    try:
        body = response.json()
        if isinstance(body, dict) and body.get("error") and "message" in body:
            return body
    except (ValueError, KeyError):
        pass
    return None


def _with_id_field(key: str, value: str) -> tuple[str, str]:
    """Make an ``include_fields``/``exclude_fields`` pair keep the bug ``id``."""
    fields = [f.strip() for f in value.split(",")]
    if key == "include_fields" and not {"id", "_default", "_all"} & set(fields):
        return key, f"{value},id"
    if key == "exclude_fields" and "id" in fields:
        return key, ",".join(f for f in fields if f != "id")
    return key, value


class Bugzilla:
    """Async Bugzilla API client"""

    def __init__(
        self,
        url: str,
        api_key: str = "",
        use_auth_header: bool = False,
        exclude: list[tuple[str, str]] | None = None,
    ):
        # Pre-parsed (field, value) rules; a bug matching all of them is excluded.
        self.exclude_rules = exclude or []
        self.base_url = url.rstrip("/")
        self.api_url = f"{self.base_url}/rest"
        self.api_key = api_key
        params = {}
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        # Only attach auth credentials when a non-empty key is provided;
        # an empty key means anonymous access (no api_key param or Authorization header).
        if api_key:
            if use_auth_header:
                headers["Authorization"] = f"Bearer {self.api_key}"
            else:
                params["api_key"] = api_key
        # We'll use a single client for the instance
        self.client = httpx.AsyncClient(
            base_url=self.api_url,
            params=params,
            timeout=30.0,
            headers=headers,
            transport=RetryTransport(),
        )

    async def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Issue a request. Surface Bugzilla's own error on HTTP errors;
        re-raise network errors untouched."""
        try:
            r = await self.client.request(method, url, **kwargs)
            r.raise_for_status()
        except httpx.HTTPStatusError as e:  # caller-fixable: surface detail
            body = _bugzilla_error_body(e.response)
            if body is not None:
                mcp_log.error(
                    f"[BZ-RES] Failed: {e.response.status_code} "
                    f"code={body.get('code')} {body.get('message')}"
                )
                raise BugzillaAPIError(e.response.status_code, body) from None
            mcp_log.error(
                f"[BZ-RES] Failed: {e.response.status_code} {e.response.text}"
            )
            raise BugzillaResponseError(e.response) from None
        except httpx.RequestError as e:  # infra fault: stay loud
            mcp_log.error(f"[BZ-RES] Network Error: {e}")
            raise
        return r

    async def close(self):
        await self.client.aclose()

    async def _find_excluded_ids(self, ids: set[int]) -> set[int]:
        """IDs among ``ids`` matching all exclude rules.

        REST searches (``id`` plus every ``FIELD=VALUE``, ANDed by Bugzilla)
        requesting only ``id``: matching happens on Bugzilla and nothing but the
        IDs of excluded bugs is ever received. Bugzilla caps the results of a
        search (default/maximum limits), so each request only asks for the IDs
        not found yet and the search repeats until nothing more matches. A page
        repeating known IDs or returning unrequested ones means completeness
        cannot be established and the lookup fails closed.
        """
        if not self.exclude_rules or not ids:
            return set()
        excluded: set[int] = set()
        while remaining := ids - excluded:
            params = [
                ("id", ",".join(str(i) for i in remaining)),
                ("include_fields", "id"),
                ("limit", 100),
                *self.exclude_rules,
            ]
            r = await self._request("GET", "/bug", params=params)
            page = {b["id"] for b in _json_or_raise(r)["bugs"]}
            if not page:
                break
            if page & excluded or not page <= ids:
                raise BugzillaAPIError(
                    502,
                    {
                        "code": 0,
                        "message": "Cannot establish the complete list of excluded bugs",
                    },
                )
            excluded |= page
        if excluded:
            mcp_log.info(f"[BZ-FILTER] Excluded bugs: {sorted(excluded)}")
        return excluded

    async def _raise_if_excluded(self, *bug_ids: int) -> None:
        if excluded := await self._find_excluded_ids(set(bug_ids)):
            raise BugzillaAPIError(
                403,
                {
                    "code": 101,
                    "message": f"Bug(s) {sorted(excluded)} excluded by the server-side filter",
                },
            )

    async def server_version(self) -> str:
        """Fetch bugzilla server version"""
        r = await self._request("GET", "/version")
        return _json_or_raise(r)["version"]

    async def server_extensions(self) -> dict[str, Any]:
        """Fetch bugzilla extensions installed on the server"""
        r = await self._request("GET", "/extensions")
        envelope = _json_or_raise(r)
        return envelope.get("extensions", envelope)

    async def server_time(self) -> dict[str, Any]:
        """Fetch bugzilla server time and timezone information"""
        r = await self._request("GET", "/time")
        return _json_or_raise(r)

    async def server_parameters(self, names: list[str] | None = None) -> dict[str, Any]:
        """Fetch bugzilla server configuration parameters"""
        r = await self._request("GET", "/parameters")
        envelope = _json_or_raise(r)
        params = envelope.get("parameters", envelope)
        if names:
            return {k: v for k, v in params.items() if k in names}
        return params

    async def bug_info(
        self,
        ids: set[int],
        include_fields: str | None = None,
        exclude_fields: str | None = None,
    ) -> dict[str, Any]:
        """Get information about a given bug or list of bugs"""

        # Excluded bugs are silently omitted, whether one or many ids were asked for
        ids = ids - await self._find_excluded_ids(ids)
        if not ids:
            return {"bugs": []}

        if len(ids) == 1:
            url = f"/bug/{next(iter(ids))}"
            params = {}
        else:
            url = "/bug"
            params = {"id": ",".join(str(i) for i in ids)}

        if include_fields:
            params["include_fields"] = include_fields
        if exclude_fields:
            params["exclude_fields"] = exclude_fields

        mcp_log.info(f"[BZ-REQ] GET {self.api_url}{url} params={params}")

        r = await self._request("GET", url, params=params)

        envelope = _json_or_raise(r)
        bugs = envelope.get("bugs", [])
        mcp_log.info(f"[BZ-RES] Retrieved {len(bugs)} bugs")
        mcp_log.debug(f"[BZ-RES] {envelope}")
        return envelope

    async def get_product(
        self, name: str, include_fields: str | None = None
    ) -> dict[str, Any]:
        """Fetch a product by name, with its components and their defaults.

        Bugzilla has no component endpoint: component defaults (assignee, QA
        contact) are only exposed nested under the parent product. The full
        payload is large, so pass ``include_fields`` (dotted paths work, e.g.
        ``components.default_assigned_to``) to keep only what is needed.
        """
        params = {"names": name}
        if include_fields:
            params["include_fields"] = include_fields
        mcp_log.info(f"[BZ-REQ] GET {self.api_url}/product params={params}")

        r = await self._request("GET", "/product", params=params)

        envelope = _json_or_raise(r)
        products = envelope.get("products", [])
        mcp_log.info(f"[BZ-RES] Retrieved {len(products)} products")
        mcp_log.debug(f"[BZ-RES] {envelope}")
        return envelope

    async def bug_flags(self, bug_id: int) -> list[dict[str, Any]]:
        """Return the flags currently set on a bug, with their instance ids.

        The default bug view omits flags on some instances (e.g. Red Hat
        Bugzilla), so we request them explicitly via include_fields.
        """
        await self._raise_if_excluded(bug_id)
        url = f"/bug/{bug_id}"
        params = {"include_fields": "id,flags"}
        mcp_log.info(f"[BZ-REQ] GET {self.api_url}{url} params={params}")

        r = await self._request("GET", url, params=params)

        bugs = _json_or_raise(r).get("bugs", [])
        flags = bugs[0].get("flags", []) if bugs else []
        mcp_log.info(f"[BZ-RES] Retrieved {len(flags)} flags for bug {bug_id}")
        return flags

    async def bug_history(
        self, bug_id: int, new_since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Get history of a bug"""
        await self._raise_if_excluded(bug_id)
        url = f"/bug/{bug_id}/history"
        params = {}
        if new_since:
            params["new_since"] = new_since.strftime("%Y-%m-%dT%H:%M:%SZ")

        mcp_log.info(f"[BZ-REQ] GET {self.api_url}{url} params={params}")

        r = await self._request("GET", url, params=params)

        data = _json_or_raise(r).get("bugs", [])
        history = data[0].get("history", []) if data else []
        mcp_log.info(f"[BZ-RES] Found {len(history)} history items")
        mcp_log.debug(f"[BZ-RES] {history}")
        return history

    async def bug_comments(
        self, bug_id: int, new_since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Get comments of a bug"""
        await self._raise_if_excluded(bug_id)
        url = f"/bug/{bug_id}/comment"
        params = {}
        if new_since:
            params["new_since"] = new_since.strftime("%Y-%m-%dT%H:%M:%SZ")

        mcp_log.info(f"[BZ-REQ] GET {self.api_url}{url} params={params}")

        r = await self._request("GET", url, params=params)

        # The response structure is {"bugs": {"<id>": {"comments": [...]}}}
        data = (
            _json_or_raise(r).get("bugs", {}).get(str(bug_id), {}).get("comments", [])
        )
        mcp_log.info(f"[BZ-RES] Found {len(data)} comments")
        mcp_log.debug(f"[BZ-RES] {data}")
        return data

    async def bugs_comments(
        self, bug_ids: list[int], new_since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Get comments of several bugs as ``{"bug_id": ..., "comments": [...]}`` items.

        One request per ``COMMENTS_BATCH_SIZE`` bugs: the first ID goes in the
        path and Bugzilla merges the repeated ``ids`` parameters into it. Any
        excluded, missing or inaccessible bug fails the whole call.
        """
        ids = list(dict.fromkeys(bug_ids))  # drop duplicates, keep the order
        await self._raise_if_excluded(*ids)

        bugs_comments: list[dict[str, Any]] = []
        for start in range(0, len(ids), COMMENTS_BATCH_SIZE):
            first, *others = ids[start : start + COMMENTS_BATCH_SIZE]
            url = f"/bug/{first}/comment"
            params: dict[str, Any] = {"ids": others} if others else {}
            if new_since:
                params["new_since"] = new_since.strftime("%Y-%m-%dT%H:%M:%SZ")

            mcp_log.info(f"[BZ-REQ] GET {self.api_url}{url} params={params}")

            r = await self._request("GET", url, params=params)

            # The response structure is {"bugs": {"<id>": {"comments": [...]}}}
            bugs_comments += [
                {"bug_id": int(bug_id), "comments": bug.get("comments", [])}
                for bug_id, bug in _json_or_raise(r).get("bugs", {}).items()
            ]

        mcp_log.info(f"[BZ-RES] Found comments of {len(bugs_comments)} bugs")
        mcp_log.debug(f"[BZ-RES] {bugs_comments}")
        return bugs_comments

    async def add_comment(
        self, bug_id: int, comment: str, is_private: bool
    ) -> dict[str, int]:
        """Add a comment to bug, which can optionally be private"""
        await self._raise_if_excluded(bug_id)
        payload = {"comment": comment, "is_private": is_private}
        url = f"/bug/{bug_id}/comment"
        mcp_log.info(f"[BZ-REQ] POST {self.api_url}{url} json={payload}")

        r = await self._request("POST", url, json=payload)

        data = _json_or_raise(r)
        mcp_log.info("[BZ-RES] Comment added successfully")
        mcp_log.debug(f"[BZ-RES] {data}")
        return data

    async def quicksearch(
        self,
        query: str,
        include_fields: str,
        limit: int,
        offset: int,
        order: str = "relevance",
    ) -> dict[str, Any]:
        """Perform a quicksearch"""
        # Quicksearch isn't a direct REST endpoint usually, but /bug with quicksearch param works

        if self.exclude_rules and not {"id", "_default", "_all"} & {
            f.strip() for f in include_fields.split(",")
        }:
            include_fields += ",id"  # needed to identify excluded bugs
        params = {
            "quicksearch": query,
            "include_fields": include_fields,
            "limit": limit,
            "offset": offset,
            "order": order,
        }

        mcp_log.info(f"[BZ-REQ] GET {self.api_url}/bug params={params}")

        r = await self._request("GET", "/bug", params=params)

        envelope = _json_or_raise(r)
        bugs = envelope.get("bugs", [])
        if self.exclude_rules:
            excluded = await self._find_excluded_ids({b["id"] for b in bugs})
            bugs = envelope["bugs"] = [b for b in bugs if b["id"] not in excluded]
        mcp_log.info(f"[BZ-RES] Found {len(bugs)} bugs")
        return envelope

    async def search(self, params: list[tuple[str, str]]) -> dict[str, Any]:
        """Search bugs with advanced search parameters (``GET /rest/bug``).

        ``params`` are ``(key, value)`` pairs as built from a ``buglist.cgi``
        query: boolean charts (``f1``/``o1``/``v1``, ``j_top``...), field
        criteria (``product``, ``cf_*``...) and result shaping
        (``include_fields``, ``limit``, ``offset``, ``order``). They are sent
        unchanged, and the values of a repeated key keep their order. Credential
        and web-UI-only keys are dropped: a pasted ``api_key`` would otherwise
        override the configured one.
        """
        params, dropped = drop_search_keys(params)
        if dropped:
            mcp_log.info(f"[BZ-REQ] Dropped search keys: {', '.join(dropped)}")

        if self.exclude_rules:
            # Excluded bugs are identified by id, so it must be in the results
            params = [_with_id_field(k, v) for k, v in params]

        mcp_log.info(f"[BZ-REQ] GET {self.api_url}/bug params={params}")

        r = await self._request("GET", "/bug", params=params)

        envelope = _json_or_raise(r)
        bugs = envelope.get("bugs", [])
        if self.exclude_rules:
            excluded = await self._find_excluded_ids({b["id"] for b in bugs})
            bugs = envelope["bugs"] = [b for b in bugs if b["id"] not in excluded]
        mcp_log.info(f"[BZ-RES] Found {len(bugs)} bugs")
        return envelope

    async def update_bug(
        self, bug_id: int, updates: dict[str, Any], comment: str = ""
    ) -> dict[str, Any]:
        """Update bug fields. Optionally add a comment with the update."""
        # Bugs referenced by the update (duplicate/dependencies) must not be excluded either
        referenced = {updates.get("dupe_of")}
        for field in ("blocks", "depends_on"):
            referenced.update(i for ids in updates.get(field, {}).values() for i in ids)
        await self._raise_if_excluded(bug_id, *referenced - {None})
        payload = updates.copy()
        if comment:
            payload["comment"] = {"body": comment}

        url = f"/bug/{bug_id}"
        mcp_log.info(f"[BZ-REQ] PUT {self.api_url}{url} json={payload}")

        r = await self._request("PUT", url, json=payload)

        data = _json_or_raise(r)
        mcp_log.info("[BZ-RES] Bug updated successfully")
        mcp_log.debug(f"[BZ-RES] {data}")
        return data

    async def create_bug(self, fields: dict[str, Any]) -> dict[str, Any]:
        """Create a new bug from the given field mapping.

        Bugzilla requires at least product, component, summary, version and
        description; instances may mandate more. The raw Bugzilla error (e.g.
        a missing required field) is surfaced to the caller.
        """
        url = "/bug"
        mcp_log.info(f"[BZ-REQ] POST {self.api_url}{url} json={fields}")

        r = await self._request("POST", url, json=fields)

        data = _json_or_raise(r)
        mcp_log.info(f"[BZ-RES] Created bug {data.get('id')}")
        mcp_log.debug(f"[BZ-RES] {data}")
        return data

    async def add_attachment(
        self, bug_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Attach a file to a bug. ``payload['data']`` is base64-encoded."""
        await self._raise_if_excluded(bug_id)
        url = f"/bug/{bug_id}/attachment"
        # Don't log the (possibly large / binary) base64 blob.
        mcp_log.info(
            f"[BZ-REQ] POST {self.api_url}{url} file_name={payload.get('file_name')!r}"
        )

        r = await self._request("POST", url, json=payload)

        data = _json_or_raise(r)
        mcp_log.info(f"[BZ-RES] Attachment(s) {data.get('ids')} added to bug {bug_id}")
        mcp_log.debug(f"[BZ-RES] {data}")
        return data

    async def list_attachments(self, bug_id: int) -> list[dict[str, Any]]:
        """List a bug's attachments (metadata only, base64 ``data`` excluded)."""
        await self._raise_if_excluded(bug_id)
        url = f"/bug/{bug_id}/attachment"
        mcp_log.info(f"[BZ-REQ] GET {self.api_url}{url} exclude_fields=data")

        r = await self._request("GET", url, params={"exclude_fields": "data"})

        # /bug/{id}/attachment returns {"bugs": {"<bug_id>": [ {att}, ... ]}}
        attachments = _json_or_raise(r).get("bugs", {}).get(str(bug_id), [])
        mcp_log.info(f"[BZ-RES] Bug {bug_id} has {len(attachments)} attachment(s)")
        return attachments

    async def get_attachment(self, attachment_id: int) -> dict[str, Any]:
        """Fetch a single attachment, including its base64-encoded ``data``."""
        url = f"/bug/attachment/{attachment_id}"
        # Don't log the (possibly large / binary) base64 blob in the response.
        mcp_log.info(f"[BZ-REQ] GET {self.api_url}{url}")

        r = await self._request("GET", url)

        # /bug/attachment/{id} returns {"attachments": {"<attachment_id>": {att}}}
        attachment = _json_or_raise(r).get("attachments", {}).get(str(attachment_id))
        if attachment is None:
            raise ValueError(f"Attachment {attachment_id} not found")
        if self.exclude_rules:
            await self._raise_if_excluded(attachment["bug_id"])
        mcp_log.info(
            f"[BZ-RES] Attachment {attachment_id} "
            f"file_name={attachment.get('file_name')!r} size={attachment.get('size')}"
        )
        return attachment
