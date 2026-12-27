from datetime import UTC, datetime

import pytest
import pytest_asyncio
import respx
from httpx import Response

from mcp_bugzilla.lib_bugzilla import (
    Bugzilla,
    BugzillaAPIError,
    BugzillaResponseError,
)
from mcp_bugzilla.mcp_utils import (
    drop_search_keys,
    is_textual,
    mcp_log,
    override_search_param,
    parse_exclude_rule,
    parse_search_query,
    safe_filename,
)

MOCK_URL = "https://bugzilla.example.com"
MOCK_API_KEY = "secret_key"


@pytest_asyncio.fixture
async def bz_client():
    client = Bugzilla(MOCK_URL, MOCK_API_KEY)
    yield client
    await client.close()


@pytest.mark.asyncio
async def test_server_version(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/version").mock(
            return_value=Response(200, json={"version": "5.0.4"})
        )
        version = await bz_client.server_version()
        assert version == "5.0.4"


@pytest.mark.asyncio
async def test_server_extensions(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/extensions").mock(
            return_value=Response(200, json={"extensions": {"MockExtension": {}}})
        )
        extensions = await bz_client.server_extensions()
        assert extensions == {"MockExtension": {}}


@pytest.mark.asyncio
async def test_server_time(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/time").mock(
            return_value=Response(
                200, json={"tz_name": "UTC", "web_time": "2026-03-18T10:00:00Z"}
            )
        )
        time_data = await bz_client.server_time()
        assert time_data["tz_name"] == "UTC"
        assert time_data["web_time"] == "2026-03-18T10:00:00Z"


@pytest.mark.asyncio
async def test_server_parameters(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/parameters").mock(
            return_value=Response(
                200,
                json={
                    "parameters": {
                        "urlbase": "http://mock",
                        "maintainer": "admin@example.com",
                    }
                },
            )
        )
        params = await bz_client.server_parameters()
        assert params["urlbase"] == "http://mock"
        assert params["maintainer"] == "admin@example.com"


@pytest.mark.asyncio
async def test_server_parameters_filtering(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/parameters").mock(
            return_value=Response(
                200,
                json={
                    "parameters": {
                        "urlbase": "http://mock",
                        "maintainer": "admin@example.com",
                    }
                },
            )
        )
        params = await bz_client.server_parameters(names=["urlbase"])
        assert params == {"urlbase": "http://mock"}


@pytest.mark.asyncio
async def test_bug_info_single(bz_client):
    """Test fetching info for a single bug ID"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route_bug = respx_mock.get("/rest/bug/123").mock(
            return_value=Response(
                200, json={"bugs": [{"id": 123, "summary": "Single Test Bug"}]}
            )
        )

        bug_env = await bz_client.bug_info({123})
        assert len(bug_env["bugs"]) == 1
        assert bug_env["bugs"][0]["id"] == 123
        assert bug_env["bugs"][0]["summary"] == "Single Test Bug"
        assert route_bug.called


@pytest.mark.asyncio
async def test_bug_info_multiple(bz_client):
    """Test fetching info for multiple bug IDs"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route_bug = respx_mock.get("/rest/bug").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {"id": 123, "summary": "Test Bug"},
                        {"id": 456, "summary": "Another Bug"},
                    ]
                },
            )
        )

        bug_env = await bz_client.bug_info({123, 456})
        assert any(b["id"] == 123 for b in bug_env["bugs"])
        assert any(b["id"] == 456 for b in bug_env["bugs"])

        assert route_bug.called
        id_param = route_bug.calls.last.request.url.params["id"]
        assert set(id_param.split(",")) == {"123", "456"}


@pytest.mark.asyncio
async def test_bug_history(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/123/history").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {
                            "id": 123,
                            "history": [
                                {
                                    "when": "2026-03-09T10:00:00Z",
                                    "who": "user@example.com",
                                }
                            ],
                        }
                    ]
                },
            )
        )

        history = await bz_client.bug_history(123)
        assert len(history) == 1
        assert history[0]["when"] == "2026-03-09T10:00:00Z"
        assert route.called
        assert "new_since" not in route.calls.last.request.url.params

        test_dt = datetime(2026, 3, 9, 0, 0, 0, tzinfo=UTC)
        history_with_since = await bz_client.bug_history(123, new_since=test_dt)
        assert len(history_with_since) == 1
        assert (
            route.calls.last.request.url.params["new_since"] == "2026-03-09T00:00:00Z"
        )


@pytest.mark.asyncio
async def test_bug_comments(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/123/comment").mock(
            return_value=Response(
                200,
                json={
                    "bugs": {
                        "123": {
                            "comments": [
                                {"id": 1, "text": "Comment 1"},
                                {"id": 2, "text": "Comment 2"},
                            ]
                        }
                    }
                },
            )
        )

        comments = await bz_client.bug_comments(123)
        assert len(comments) == 2
        assert comments[0]["text"] == "Comment 1"
        assert route.called
        assert "new_since" not in route.calls.last.request.url.params

        test_dt = datetime(2000, 1, 1, 0, 0, 0, tzinfo=UTC)
        comments_with_since = await bz_client.bug_comments(123, new_since=test_dt)
        assert len(comments_with_since) == 2
        assert (
            route.calls.last.request.url.params["new_since"] == "2000-01-01T00:00:00Z"
        )


@pytest.mark.asyncio
async def test_bug_comments_non_json_response_surfaces_context(bz_client):
    """A 200 with HTML must report the status, content type and body, and must
    not echo the API key back."""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/bug/123/comment").mock(
            return_value=Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text="<!DOCTYPE html><html><body>Checking your browser</body></html>",
            )
        )

        with pytest.raises(BugzillaResponseError) as exc_info:
            await bz_client.bug_comments(123)

    message = str(exc_info.value)
    assert "HTTP 200" in message
    assert "text/html" in message
    assert "Checking your browser" in message
    assert MOCK_API_KEY not in message


def _comments_response(request):
    """Answer like Bugzilla: an object keyed by the path ID and the `ids` ones."""
    ids = [request.url.path.split("/")[-2], *request.url.params.get_list("ids")]
    return Response(
        200,
        json={
            "bugs": {i: {"comments": [{"text": f"Comment of {i}"}]} for i in ids},
            "comments": {},
        },
    )


@pytest.mark.asyncio
async def test_bugs_comments_uses_one_request(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/3/comment").mock(
            side_effect=_comments_response
        )

        result = await bz_client.bugs_comments(
            [3, 1, 3, 2], new_since=datetime(2026, 3, 9, tzinfo=UTC)
        )

        assert sorted(result, key=lambda b: b["bug_id"]) == [
            {"bug_id": 1, "comments": [{"text": "Comment of 1"}]},
            {"bug_id": 2, "comments": [{"text": "Comment of 2"}]},
            {"bug_id": 3, "comments": [{"text": "Comment of 3"}]},
        ]
        assert route.call_count == 1
        params = route.calls.last.request.url.params
        assert params.get_list("ids") == ["1", "2"]  # duplicates dropped
        assert params["new_since"] == "2026-03-09T00:00:00Z"
        assert params["api_key"] == MOCK_API_KEY


@pytest.mark.asyncio
async def test_bugs_comments_splits_into_batches(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get(path__regex=r"^/rest/bug/\d+/comment$").mock(
            side_effect=_comments_response
        )

        result = await bz_client.bugs_comments(list(range(1, 202)))

        assert sorted(b["bug_id"] for b in result) == list(range(1, 202))
        assert [c.request.url.path for c in route.calls] == [
            "/rest/bug/1/comment",
            "/rest/bug/101/comment",
            "/rest/bug/201/comment",
        ]


@pytest.mark.asyncio
async def test_bugs_comments_bad_id_fails_whole_call(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/bug/1/comment").mock(
            return_value=Response(
                404,
                json={
                    "error": True,
                    "code": 101,
                    "message": "Bug #5 does not exist.",
                },
            )
        )

        with pytest.raises(BugzillaAPIError, match="Bug #5 does not exist") as exc:
            await bz_client.bugs_comments([1, 5])
        assert exc.value.code == 101


@pytest.mark.asyncio
async def test_bugs_comments_excluded_bug_fails_before_fetching():
    bz = Bugzilla(MOCK_URL, exclude=[parse_exclude_rule("summary=EMBARGOED")])
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        # The comment route is not mocked: requesting it would fail the test
        respx_mock.get("/rest/bug").mock(
            side_effect=[
                Response(200, json={"bugs": [{"id": 5}]}),
                Response(200, json={"bugs": []}),
            ]
        )

        with pytest.raises(BugzillaAPIError, match=r"\[5\] excluded") as exc:
            await bz.bugs_comments([1, 5])
        assert exc.value.code == 101
    await bz.close()


@pytest.mark.asyncio
async def test_add_comment(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        fake_response = {"id": 101}
        route = respx_mock.post("/rest/bug/123/comment").mock(
            return_value=Response(201, json=fake_response)
        )

        resp = await bz_client.add_comment(123, "New comment", is_private=False)
        assert resp == fake_response

        # Verify call arguments
        assert route.called
        assert bz_client.api_key in str(route.calls.last.request.url)


@pytest.mark.asyncio
async def test_create_bug(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.post("/rest/bug").mock(
            return_value=Response(200, json={"id": 777})
        )

        fields = {
            "product": "TestProduct",
            "component": "TestComponent",
            "summary": "A new bug",
            "version": "unspecified",
            "description": "Steps to reproduce ...",
        }
        resp = await bz_client.create_bug(fields)

        assert resp == {"id": 777}
        assert route.called
        # API key is forwarded and the fields are in the POST body.
        assert bz_client.api_key in str(route.calls.last.request.url)
        body = route.calls.last.request.content
        assert b'"product"' in body
        assert b"TestComponent" in body


@pytest.mark.asyncio
async def test_create_bug_missing_required_field_surfaces_error(bz_client):
    """A Bugzilla validation error (missing field) propagates to the caller."""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.post("/rest/bug").mock(
            return_value=Response(
                400,
                json={
                    "error": True,
                    "message": "You must select/enter a component.",
                    "code": 106,
                },
            )
        )

        with pytest.raises(Exception) as exc_info:
            await bz_client.create_bug({"product": "P", "summary": "S"})

        assert (
            "400" in str(exc_info.value) or "component" in str(exc_info.value).lower()
        )


@pytest.mark.asyncio
async def test_add_attachment(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.post("/rest/bug/123/attachment").mock(
            return_value=Response(201, json={"ids": [42]})
        )

        payload = {
            "ids": [123],
            "file_name": "log.txt",
            "summary": "failing testsuite output",
            "data": "aGVsbG8=",  # base64("hello")
            "content_type": "text/plain",
        }
        resp = await bz_client.add_attachment(123, payload)

        assert resp == {"ids": [42]}
        assert route.called
        body = route.calls.last.request.content
        assert b"aGVsbG8=" in body
        assert b"log.txt" in body


@pytest.mark.asyncio
async def test_list_attachments(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/123/attachment").mock(
            return_value=Response(
                200,
                json={
                    "bugs": {
                        "123": [
                            {
                                "id": 42,
                                "file_name": "log.txt",
                                "content_type": "text/plain",
                                "size": 5,
                            },
                            {
                                "id": 43,
                                "file_name": "patch.diff",
                                "content_type": "text/x-patch",
                                "size": 10,
                            },
                        ]
                    },
                    "attachments": {},
                },
            )
        )

        attachments = await bz_client.list_attachments(123)

        assert [a["id"] for a in attachments] == [42, 43]
        assert all("data" not in a for a in attachments)
        assert route.called
        # exclude_fields=data must be sent (alongside the client's api_key param)
        assert route.calls.last.request.url.params["exclude_fields"] == "data"
        assert route.calls.last.request.url.params["api_key"] == MOCK_API_KEY


@pytest.mark.asyncio
async def test_get_attachment(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/attachment/42").mock(
            return_value=Response(
                200,
                json={
                    "attachments": {
                        "42": {
                            "id": 42,
                            "file_name": "log.txt",
                            "content_type": "text/plain",
                            "size": 5,
                            "data": "aGVsbG8=",  # base64("hello")
                        }
                    },
                    "bugs": {},
                },
            )
        )

        att = await bz_client.get_attachment(42)

        assert att["id"] == 42
        assert att["data"] == "aGVsbG8="
        assert route.called


@pytest.mark.asyncio
async def test_get_attachment_missing_raises(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/bug/attachment/999").mock(
            return_value=Response(200, json={"attachments": {}, "bugs": {}})
        )

        with pytest.raises(ValueError, match="999 not found"):
            await bz_client.get_attachment(999)


@pytest.mark.asyncio
async def test_quicksearch(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug").mock(
            return_value=Response(200, json={"bugs": [{"id": 1}, {"id": 2}]})
        )

        # Test with explicit arguments (mandatory in mcp_utils)
        search_env = await bz_client.quicksearch(
            "product:Foo", include_fields="id,product", limit=50, offset=0
        )
        assert len(search_env["bugs"]) == 2

        # Verify call arguments
        assert route.called
        params = route.calls.last.request.url.params
        assert params["quicksearch"] == "product:Foo"
        assert params["limit"] == "50"
        assert params["offset"] == "0"
        assert "include_fields" in params
        assert params["include_fields"] == "id,product"
        assert params["order"] == "relevance"


@pytest.mark.asyncio
async def test_quicksearch_custom_order(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug").mock(
            return_value=Response(200, json={"bugs": [{"id": 42}]})
        )

        search_env = await bz_client.quicksearch(
            "product:Foo",
            include_fields="id,product",
            limit=10,
            offset=0,
            order="bug_id DESC",
        )
        assert len(search_env["bugs"]) == 1
        assert route.called
        params = route.calls.last.request.url.params
        assert params["order"] == "bug_id DESC"


@pytest.mark.asyncio
async def test_search_sends_params_unchanged_and_in_order(bz_client):
    params = [
        ("bug_status", "NEW"),
        ("f1", "cf_foo"),
        ("o1", "equals"),
        ("v1", "a b"),
        ("j_top", "OR"),
        ("bug_status", "CONFIRMED"),
        ("cf_bar", "x"),
        ("v2", ""),
        ("include_fields", "id,summary"),
        ("limit", "50"),
    ]
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug").mock(
            return_value=Response(200, json={"bugs": [{"id": 1}]})
        )
        res = await bz_client.search(params)

    assert res == {"bugs": [{"id": 1}]}
    sent = route.calls.last.request.url.params
    # httpx groups a repeated key's values together; their order is what counts
    assert sorted(sent.multi_items()) == sorted([("api_key", MOCK_API_KEY), *params])
    assert sent.get_list("bug_status") == ["NEW", "CONFIRMED"]


@pytest.mark.asyncio
async def test_search_drops_pasted_credentials_and_ui_keys(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug").mock(
            return_value=Response(200, json={"bugs": []})
        )
        await bz_client.search(
            [
                ("api_key", "PASTED"),
                ("Bugzilla_api_key", "PASTED"),
                ("Bugzilla_login", "someone"),
                ("Bugzilla_password", "PASTED"),
                ("columnlist", "bug_status,short_desc"),
                ("ctype", "csv"),
                ("product", "Foo"),
            ]
        )

    sent = route.calls.last.request.url.params
    assert list(sent.multi_items()) == [("api_key", MOCK_API_KEY), ("product", "Foo")]


@pytest.mark.asyncio
async def test_search_never_logs_dropped_values(bz_client, caplog, monkeypatch):
    monkeypatch.setattr(mcp_log, "propagate", True)  # mcp_log doesn't propagate
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/bug").mock(return_value=Response(200, json={"bugs": []}))
        with caplog.at_level("DEBUG", logger=mcp_log.name):
            await bz_client.search([("api_key", "PASTED"), ("product", "Foo")])

    assert "PASTED" not in caplog.text
    assert "Dropped search keys: api_key" in caplog.text


@pytest.mark.asyncio
async def test_search_surfaces_bugzilla_error(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/bug").mock(
            return_value=Response(
                400,
                json={
                    "error": True,
                    "code": 108,
                    "message": "Can't use cf_nope as a field name.",
                },
            )
        )
        with pytest.raises(BugzillaAPIError) as exc:
            await bz_client.search([("f1", "cf_nope"), ("o1", "equals"), ("v1", "x")])

    assert exc.value.code == 108
    assert "cf_nope" in exc.value.message


@pytest.mark.asyncio
async def test_bug_flags(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/123").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {
                            "id": 123,
                            "flags": [
                                {
                                    "id": 6228688,
                                    "type_id": 16,
                                    "name": "needinfo",
                                    "status": "?",
                                    "setter": "user@example.com",
                                    "requestee": "dev@example.com",
                                }
                            ],
                        }
                    ]
                },
            )
        )
        flags = await bz_client.bug_flags(123)

        assert route.called
        # flags must be requested explicitly, else this instance omits them
        assert route.calls.last.request.url.params.get("include_fields") == "id,flags"
        assert len(flags) == 1
        assert flags[0]["name"] == "needinfo"
        assert flags[0]["id"] == 6228688


@pytest.mark.asyncio
async def test_bug_flags_empty(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/bug/123").mock(
            return_value=Response(200, json={"bugs": [{"id": 123}]})
        )
        flags = await bz_client.bug_flags(123)
        assert flags == []


@pytest.mark.asyncio
async def test_update_bug_single_field(bz_client):
    """Test updating a single field"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {
                            "id": 123,
                            "changes": {
                                "priority": {"removed": "low", "added": "high"}
                            },
                            "last_change_time": "2026-03-09T10:00:00Z",
                        }
                    ]
                },
            )
        )

        result = await bz_client.update_bug(bug_id=123, updates={"priority": "high"})

        assert result["bugs"][0]["id"] == 123
        assert "priority" in result["bugs"][0]["changes"]
        assert result["bugs"][0]["changes"]["priority"]["added"] == "high"


@pytest.mark.asyncio
async def test_update_bug_multiple_fields(bz_client):
    """Test updating multiple fields simultaneously"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {
                            "id": 123,
                            "changes": {
                                "priority": {"removed": "low", "added": "high"},
                                "severity": {"removed": "medium", "added": "urgent"},
                                "status": {"removed": "NEW", "added": "ASSIGNED"},
                            },
                        }
                    ]
                },
            )
        )

        result = await bz_client.update_bug(
            bug_id=123,
            updates={"priority": "high", "severity": "urgent", "status": "ASSIGNED"},
        )

        changes = result["bugs"][0]["changes"]
        assert len(changes) == 3
        assert changes["priority"]["added"] == "high"
        assert changes["severity"]["added"] == "urgent"
        assert changes["status"]["added"] == "ASSIGNED"


@pytest.mark.asyncio
async def test_update_bug_with_comment(bz_client):
    """Test bug update with optional comment"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {
                            "id": 123,
                            "changes": {
                                "status": {"removed": "NEW", "added": "CLOSED"},
                                "resolution": {"removed": "", "added": "FIXED"},
                            },
                        }
                    ]
                },
            )
        )

        result = await bz_client.update_bug(
            bug_id=123,
            updates={"status": "CLOSED", "resolution": "FIXED"},
            comment="Fixed in commit abc123",
        )

        assert result["bugs"][0]["id"] == 123
        # Verify comment was included in request
        assert route.called
        request_body = route.calls.last.request.content
        assert b"Fixed in commit abc123" in request_body


@pytest.mark.asyncio
async def test_update_bug_close_with_resolution(bz_client):
    """Test closing a bug with required resolution"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {
                            "id": 123,
                            "changes": {
                                "status": {"removed": "ASSIGNED", "added": "CLOSED"},
                                "resolution": {"removed": "", "added": "FIXED"},
                            },
                        }
                    ]
                },
            )
        )

        result = await bz_client.update_bug(
            bug_id=123, updates={"status": "CLOSED", "resolution": "FIXED"}
        )

        changes = result["bugs"][0]["changes"]
        assert changes["status"]["added"] == "CLOSED"
        assert changes["resolution"]["added"] == "FIXED"


@pytest.mark.asyncio
async def test_update_bug_duplicate_fields(bz_client):
    """Test marking bug as duplicate"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                200,
                json={
                    "bugs": [
                        {
                            "id": 123,
                            "changes": {
                                "status": {"removed": "NEW", "added": "CLOSED"},
                                "resolution": {"removed": "", "added": "DUPLICATE"},
                                "dupe_of": {"removed": "", "added": "456"},
                            },
                        }
                    ]
                },
            )
        )

        result = await bz_client.update_bug(
            bug_id=123,
            updates={"status": "CLOSED", "resolution": "DUPLICATE", "dupe_of": 456},
        )

        changes = result["bugs"][0]["changes"]
        assert changes["resolution"]["added"] == "DUPLICATE"
        assert changes["dupe_of"]["added"] == "456"


@pytest.mark.asyncio
async def test_update_bug_not_found(bz_client):
    """Test error handling for non-existent bug"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/999999").mock(
            return_value=Response(
                404,
                json={
                    "error": True,
                    "message": "Bug #999999 does not exist.",
                    "code": 101,
                },
            )
        )

        with pytest.raises(Exception) as exc_info:
            await bz_client.update_bug(bug_id=999999, updates={"priority": "high"})

        assert "does not exist" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_update_bug_invalid_value_404_surfaces_message(bz_client):
    """Ensure Bugzilla's error message is surfaced for a 404 response with a JSON error body."""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                404,
                json={
                    "code": 51,
                    "error": True,
                    "message": "There is no status named 'CLOSED'.",
                },
            )
        )

        with pytest.raises(Exception) as exc_info:
            await bz_client.update_bug(
                bug_id=123, updates={"status": "CLOSED", "resolution": "FIXED"}
            )

        assert "no status named 'closed'" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_update_bug_permission_denied(bz_client):
    """Test error handling for insufficient permissions"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                401,
                json={
                    "error": True,
                    "message": "You are not authorized to edit this bug",
                    "code": 102,
                },
            )
        )

        with pytest.raises(Exception) as exc_info:
            await bz_client.update_bug(
                bug_id=123, updates={"assigned_to": "other@example.com"}
            )

        assert (
            "401" in str(exc_info.value)
            or "not authorized" in str(exc_info.value).lower()
        )


@pytest.mark.asyncio
async def test_update_bug_validation_error(bz_client):
    """Test validation error for invalid field combinations"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(
                400,
                json={
                    "error": True,
                    "message": "You must provide a resolution when status is CLOSED",
                    "code": 121,
                },
            )
        )

        with pytest.raises(Exception) as exc_info:
            await bz_client.update_bug(
                bug_id=123,
                updates={"status": "CLOSED"},  # Missing required resolution
            )

        assert (
            "400" in str(exc_info.value) or "resolution" in str(exc_info.value).lower()
        )


@pytest.mark.asyncio
async def test_update_bug_empty_updates(bz_client):
    """Test behavior with empty updates dictionary"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.put("/rest/bug/123").mock(
            return_value=Response(200, json={"bugs": [{"id": 123, "changes": {}}]})
        )

        result = await bz_client.update_bug(bug_id=123, updates={})

        assert result["bugs"][0]["changes"] == {}


@pytest.mark.asyncio
async def test_update_bug_comment_only(bz_client):
    """Test adding comment without field updates"""
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.put("/rest/bug/123").mock(
            return_value=Response(200, json={"bugs": [{"id": 123, "changes": {}}]})
        )

        result = await bz_client.update_bug(
            bug_id=123, updates={}, comment="Just adding a comment"
        )

        assert result["bugs"][0]["id"] == 123
        assert route.called
        request_body = route.calls.last.request.content
        assert b"Just adding a comment" in request_body


@pytest.mark.parametrize(
    "content_type,expected",
    [
        ("text/plain", True),
        ("text/x-log", True),
        ("text/plain; charset=utf-8", True),
        ("TEXT/PLAIN", True),
        ("application/json", True),
        ("application/xml", True),
        ("application/x-yaml", True),
        ("image/svg+xml", True),
        ("application/foo+xml", True),
        ("application/vnd.api+json", True),
        ("text/x-patch", True),
        ("application/x-diff", True),
        ("application/octet-stream", False),
        ("image/png", False),
        ("application/pdf", False),
        ("", False),
        (None, False),
    ],
)
def test_is_textual(content_type, expected):
    assert is_textual(content_type) is expected


@pytest.mark.parametrize(
    "name,expected",
    [
        ("report.txt", "report.txt"),
        ("../../etc/passwd", "passwd"),
        ("/abs/path/file.log", "file.log"),
        ("weird name!@#.txt", "weird_name___.txt"),
        ("café.txt", "caf_.txt"),
        (None, "attachment-7"),
        ("", "attachment-7"),
        ("...", "attachment-7"),
        ("///", "attachment-7"),
    ],
)
def test_safe_filename(name, expected):
    assert safe_filename(name, 7) == expected


# ---------------------------------------------------------------------------
# Anonymous client (empty api_key)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_anonymous_client_sends_no_api_key_param():
    """A Bugzilla client created with an empty key must not send the api_key param."""
    anon = Bugzilla(MOCK_URL, api_key="")
    try:
        async with respx.mock(base_url=MOCK_URL) as respx_mock:
            route = respx_mock.get("/rest/bug/1").mock(
                return_value=Response(200, json={"bugs": [{"id": 1}]})
            )
            await anon.bug_info({1})
            assert "api_key" not in route.calls.last.request.url.params
    finally:
        await anon.close()


@pytest.mark.asyncio
async def test_anonymous_client_sends_no_auth_header():
    """A Bugzilla client created with an empty key must not send Authorization header."""
    anon = Bugzilla(MOCK_URL, api_key="")
    try:
        assert "Authorization" not in anon.client.headers
    finally:
        await anon.close()


@pytest.mark.asyncio
async def test_authenticated_client_sends_api_key_param():
    """A Bugzilla client with a non-empty key must send api_key as query param by default."""
    client = Bugzilla(MOCK_URL, api_key="mykey")
    try:
        async with respx.mock(base_url=MOCK_URL) as respx_mock:
            route = respx_mock.get("/rest/bug/1").mock(
                return_value=Response(200, json={"bugs": [{"id": 1}]})
            )
            await client.bug_info({1})
            assert route.calls.last.request.url.params["api_key"] == "mykey"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_bearer_client_sends_auth_header_not_param():
    """A Bugzilla client in bearer mode must send Authorization header, not api_key param."""
    client = Bugzilla(MOCK_URL, api_key="bearerkey", use_auth_header=True)
    try:
        async with respx.mock(base_url=MOCK_URL) as respx_mock:
            route = respx_mock.get("/rest/bug/1").mock(
                return_value=Response(200, json={"bugs": [{"id": 1}]})
            )
            await client.bug_info({1})
            assert "api_key" not in route.calls.last.request.url.params
            assert "authorization" in dict(route.calls.last.request.headers)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_bug_info_forwards_field_selection(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/123").mock(
            return_value=Response(200, json={"bugs": [{"id": 123}], "faults": []})
        )
        await bz_client.bug_info(
            {123}, include_fields="id,status", exclude_fields="cc_detail"
        )
        q = route.calls.last.request.url.params
        assert q.get("include_fields") == "id,status"
        assert q.get("exclude_fields") == "cc_detail"


@pytest.mark.asyncio
async def test_bug_info_omits_field_selection_when_none(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug/123").mock(
            return_value=Response(200, json={"bugs": [{"id": 123}], "faults": []})
        )
        await bz_client.bug_info({123})
        q = route.calls.last.request.url.params
        assert "include_fields" not in q
        assert "exclude_fields" not in q


@pytest.mark.asyncio
async def test_get_product_returns_envelope(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/product").mock(
            return_value=Response(
                200,
                json={
                    "products": [
                        {
                            "id": 15,
                            "name": "ProdX",
                            "components": [
                                {
                                    "id": 1421,
                                    "name": "Release Notes",
                                    "default_assigned_to": "dev@example.com",
                                    "default_qa_contact": "qa@example.com",
                                    "is_active": True,
                                }
                            ],
                        }
                    ]
                },
            )
        )

        envelope = await bz_client.get_product(
            "ProdX", include_fields="name,components.name"
        )

        assert envelope["products"][0]["components"][0]["name"] == "Release Notes"
        params = route.calls.last.request.url.params
        assert params["names"] == "ProdX"
        assert params["include_fields"] == "name,components.name"


@pytest.mark.asyncio
async def test_get_product_error_body_surfaced(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/product").mock(
            return_value=Response(
                404,
                json={"error": True, "code": 51, "message": "No product named 'Nope'."},
            )
        )

        with pytest.raises(BugzillaAPIError) as exc:
            await bz_client.get_product("Nope")

        assert exc.value.code == 51
        assert "No product named" in exc.value.message


@pytest.mark.asyncio
async def test_exclude_rules():
    bz = Bugzilla(
        MOCK_URL,
        MOCK_API_KEY,
        exclude=[
            parse_exclude_rule("summary=EMBARGOED"),
            parse_exclude_rule("product=Sec Inc"),
        ],
    )
    seen = []
    try:
        async with respx.mock(base_url=MOCK_URL, assert_all_called=False) as respx_mock:

            def handler(request):
                q = request.url.params
                if q.get("include_fields") == "id":
                    # server-side lookup: a single request carrying every rule
                    seen.append((q["summary"], q["product"]))
                    hit = [{"id": 2}] if "2" in q["id"].split(",") else []
                    return Response(200, json={"bugs": hit})
                return Response(200, json={"bugs": [{"id": 1}, {"id": 2}, {"id": 3}]})

            respx_mock.get("/rest/bug").mock(side_effect=handler)
            comments = respx_mock.get("/rest/bug/2/comment").mock(
                return_value=Response(200, json={"bugs": {}})
            )

            res = await bz.quicksearch("x", "summary", 50, 0)
            assert [b["id"] for b in res["bugs"]] == [1, 3]
            assert set(seen) == {
                ("EMBARGOED", "Sec Inc")
            }  # every request has all rules

            respx_mock.get("/rest/bug/1").mock(
                return_value=Response(200, json={"bugs": [{"id": 1}]})
            )
            res = await bz.bug_info({1, 2})
            assert [b["id"] for b in res["bugs"]] == [1]

            assert await bz.bug_info({2}) == {"bugs": []}
            with pytest.raises(BugzillaAPIError):
                await bz.bug_comments(2)
            assert not comments.called

            put = respx_mock.put("/rest/bug/1").mock(
                return_value=Response(200, json={"bugs": []})
            )
            for updates in (
                {"dupe_of": 2},
                {"depends_on": {"add": [3, 2]}},
                {"blocks": {"remove": [2]}},
            ):
                with pytest.raises(BugzillaAPIError):
                    await bz.update_bug(1, updates)
            assert not put.called
            await bz.update_bug(1, {"dupe_of": 3, "depends_on": {"add": [3]}})
            assert put.called
    finally:
        await bz.close()


@pytest.mark.asyncio
async def test_exclude_lookup_is_exhaustive_and_fails_closed():
    bz = Bugzilla(MOCK_URL, exclude=[parse_exclude_rule("summary=EMBARGOED")])
    try:
        async with respx.mock(base_url=MOCK_URL) as respx_mock:
            matching = list(range(1, 8))  # server returns at most 3 per page

            def paged(request):
                q = request.url.params
                assert q["limit"] and q["include_fields"] == "id"
                asked = {int(i) for i in q["id"].split(",")}
                hits = [i for i in matching if i in asked]
                return Response(200, json={"bugs": [{"id": i} for i in hits[:3]]})

            route = respx_mock.get("/rest/bug").mock(side_effect=paged)
            assert await bz._find_excluded_ids(set(range(1, 10))) == set(matching)
            assert route.call_count == 4  # pages of 3, 3, 1, then an empty one

            # a server repeating known ids never advances: fail closed
            route.mock(side_effect=lambda r: Response(200, json={"bugs": [{"id": 1}]}))
            with pytest.raises(BugzillaAPIError):
                await bz._find_excluded_ids({1, 2})
    finally:
        await bz.close()


@pytest.mark.asyncio
async def test_search_honours_exclude_rules():
    bz = Bugzilla(MOCK_URL, exclude=[parse_exclude_rule("summary=EMBARGOED")])
    searches = []
    try:
        async with respx.mock(base_url=MOCK_URL) as respx_mock:

            def handler(request):
                q = request.url.params
                if q.get("include_fields") == "id" and "summary" in q:
                    # the exclusion lookup: bug 2 matches the rule
                    hit = [{"id": 2}] if "2" in q["id"].split(",") else []
                    return Response(200, json={"bugs": hit})
                searches.append(q)
                return Response(200, json={"bugs": [{"id": 1}, {"id": 2}, {"id": 3}]})

            respx_mock.get("/rest/bug").mock(side_effect=handler)

            res = await bz.search([("product", "Foo"), ("include_fields", "summary")])
            assert [b["id"] for b in res["bugs"]] == [1, 3]
            # id was added so excluded bugs can be recognised
            assert searches[-1]["include_fields"] == "summary,id"

            await bz.search([("include_fields", "_default")])
            assert searches[-1]["include_fields"] == "_default"

            await bz.search([("exclude_fields", "id,cc")])
            assert searches[-1]["exclude_fields"] == "cc"
    finally:
        await bz.close()


@pytest.mark.asyncio
async def test_search_without_exclusions_does_not_require_id(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        route = respx_mock.get("/rest/bug").mock(
            return_value=Response(200, json={"bugs": [{"summary": "no id"}]})
        )
        res = await bz_client.search(
            [("include_fields", "summary"), ("exclude_fields", "id")]
        )
    assert res["bugs"] == [{"summary": "no id"}]
    sent = route.calls.last.request.url.params
    assert sent["include_fields"] == "summary"
    assert sent["exclude_fields"] == "id"


@pytest.mark.asyncio
async def test_quicksearch_without_exclusions_does_not_require_id(bz_client):
    async with respx.mock(base_url=MOCK_URL) as respx_mock:
        respx_mock.get("/rest/bug").mock(
            return_value=Response(200, json={"bugs": [{"summary": "no id"}]})
        )
        res = await bz_client.quicksearch("x", "summary", 50, 0)
        assert res["bugs"] == [{"summary": "no id"}]


def test_no_exclude_rules_by_default():
    assert Bugzilla(MOCK_URL).exclude_rules == []


def test_parse_exclude_rule():
    assert parse_exclude_rule("summary=EMBARGOED") == ("summary", "EMBARGOED")
    assert parse_exclude_rule("product=Sec Inc") == ("product", "Sec Inc")
    for bad in ["", "summary", "summary=", "sumary=x", "id=1", "summary=a&product=b"]:
        with pytest.raises(ValueError):
            parse_exclude_rule(bad)


def test_parse_search_query_keeps_repeated_keys_in_order():
    assert parse_search_query(
        "bug_status=NEW&product=openSUSE&bug_status=CONFIRMED"
    ) == [
        ("bug_status", "NEW"),
        ("product", "openSUSE"),
        ("bug_status", "CONFIRMED"),
    ]


def test_parse_search_query_full_url_and_prefixes():
    expected = [("f1", "cf_foo"), ("o1", "equals"), ("v1", "a b"), ("j_top", "OR")]
    query = "f1=cf_foo&o1=equals&v1=a+b&j_top=OR"
    for text in [
        f"https://bugzilla.example.com/buglist.cgi?{query}",
        f"https://bugzilla.example.com/buglist.cgi?{query}#top",
        f"buglist.cgi?{query}",
        f"?{query}",
        f"  {query}\n",
    ]:
        assert parse_search_query(text) == expected, text


def test_parse_search_query_question_mark_inside_value_is_kept():
    assert parse_search_query("short_desc=why?&o1=isempty") == [
        ("short_desc", "why?"),
        ("o1", "isempty"),
    ]


def test_parse_search_query_keeps_blank_values():
    assert parse_search_query("f1=cf_foo&o1=isempty&v1=") == [
        ("f1", "cf_foo"),
        ("o1", "isempty"),
        ("v1", ""),
    ]


def test_parse_search_query_empty():
    for text in ["", "   ", "?", "https://bugzilla.example.com/buglist.cgi?"]:
        assert parse_search_query(text) == [], text
    assert parse_search_query({}) == []


def test_parse_search_query_dict():
    assert parse_search_query(
        {"product": "openSUSE", "bug_status": ["NEW", "CONFIRMED"], "limit": 10}
    ) == [
        ("product", "openSUSE"),
        ("bug_status", "NEW"),
        ("bug_status", "CONFIRMED"),
        ("limit", "10"),
    ]


def test_parse_search_query_dict_rejects_unsupported_values():
    for bad in [
        {"product": {"name": "x"}},
        {"product": None},
        {"is_open": True},
        {"bug_status": ["NEW", None]},
        {"bug_status": [["NEW"]]},
    ]:
        with pytest.raises(TypeError, match=repr(next(iter(bad)))):
            parse_search_query(bad)


def test_parse_search_query_rejects_other_types():
    with pytest.raises(TypeError, match="Unsupported query type"):
        parse_search_query(["product=x"])


def test_drop_search_keys():
    pairs = [
        ("product", "openSUSE"),
        ("api_key", "LEAKED"),
        ("Bugzilla_api_key", "LEAKED"),
        ("columnlist", "bug_status,short_desc"),
        ("list_id", "123"),
        ("bug_status", "NEW"),
        ("ctype", "csv"),
        ("bug_status", "CONFIRMED"),
    ]
    kept, dropped = drop_search_keys(pairs)
    assert kept == [
        ("product", "openSUSE"),
        ("bug_status", "NEW"),
        ("bug_status", "CONFIRMED"),
    ]
    assert dropped == ["Bugzilla_api_key", "api_key", "columnlist", "ctype", "list_id"]


def test_drop_search_keys_is_case_sensitive():
    # Bugzilla's own parameter names are case-sensitive; API_KEY means nothing to it
    kept, dropped = drop_search_keys([("API_KEY", "x")])
    assert kept == [("API_KEY", "x")]
    assert dropped == []


def test_override_search_param_precedence():
    pairs = [("bug_status", "NEW"), ("limit", "10"), ("bug_status", "CONFIRMED")]
    rest = [("bug_status", "NEW"), ("bug_status", "CONFIRMED")]
    # explicit value wins over the query and the default
    assert override_search_param(pairs, "limit", 5, 50) == [*rest, ("limit", "5")]
    # query value wins over the default
    assert override_search_param(pairs, "limit", None, 50) == [*rest, ("limit", "10")]
    # default when neither sets it
    assert override_search_param(rest, "limit", None, 50) == [*rest, ("limit", "50")]
    # nothing set at all: key absent
    assert override_search_param(rest, "order") == rest


def test_override_search_param_keeps_only_first_query_value():
    pairs = [("order", "bug_id DESC"), ("order", "changeddate")]
    assert override_search_param(pairs, "order") == [("order", "bug_id DESC")]


def test_override_search_param_blank_counts_as_not_set():
    pairs = [("include_fields", "")]
    assert override_search_param(pairs, "include_fields", "", "id,summary") == [
        ("include_fields", "id,summary")
    ]
    assert override_search_param([("order", "")], "order") == []


def test_override_search_param_zero_is_a_value():
    assert override_search_param([("offset", "20")], "offset", 0) == [("offset", "0")]
