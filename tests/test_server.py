import asyncio
import base64
import os
from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastmcp.exceptions import ToolError

from mcp_bugzilla import server
from mcp_bugzilla.lib_bugzilla import BugzillaAPIError


def _fake_bz(attachment):
    """A stand-in Bugzilla client exposing only get_attachment/list_attachments.

    The @mcp.tool decorator returns the function unchanged and Depends(get_bz) is
    NOT resolved on a direct call, so tests must pass bz= explicitly.
    """
    bz = AsyncMock()
    bz.get_attachment = AsyncMock(return_value=attachment)
    return bz


@pytest.mark.asyncio
async def test_download_attachment_text_inline(tmp_path):
    server.download_dir = str(tmp_path)
    att = {
        "id": 42,
        "file_name": "log.txt",
        "content_type": "text/plain",
        "size": 5,
        "is_private": False,
        "is_obsolete": False,
        "data": base64.b64encode(b"hello").decode(),
    }

    result = await server.download_attachment(attachment_id=42, bz=_fake_bz(att))

    assert result["mode"] == "text"
    assert result["content"] == "hello"
    assert result["file_name"] == "log.txt"
    # Inline delivery must not touch the disk.
    assert os.listdir(tmp_path) == []


@pytest.mark.asyncio
async def test_download_attachment_binary_saved(tmp_path):
    server.download_dir = str(tmp_path)
    blob = b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03"
    att = {
        "id": 7,
        "file_name": "image.png",
        "content_type": "application/octet-stream",
        "size": len(blob),
        "is_private": False,
        "is_obsolete": False,
        "data": base64.b64encode(blob).decode(),
    }

    result = await server.download_attachment(attachment_id=7, bz=_fake_bz(att))

    assert result["mode"] == "saved"
    assert result["size"] == len(blob)
    saved = result["path"]
    assert os.path.isfile(saved)
    content = await asyncio.to_thread(lambda: Path(saved).read_bytes())
    assert content == blob


@pytest.mark.asyncio
async def test_download_attachment_oversized_text_saved(tmp_path):
    server.download_dir = str(tmp_path)
    big = b"a" * (server.MAX_INLINE_BYTES + 1)
    att = {
        "id": 8,
        "file_name": "huge.log",
        "content_type": "text/plain",
        "data": base64.b64encode(big).decode(),
    }

    result = await server.download_attachment(attachment_id=8, bz=_fake_bz(att))

    assert result["mode"] == "saved"
    assert os.path.isfile(result["path"])


@pytest.mark.asyncio
async def test_download_attachment_filename_traversal_neutralized(tmp_path):
    server.download_dir = str(tmp_path)
    att = {
        "id": 9,
        "file_name": "../../../etc/evil.bin",
        "content_type": "application/octet-stream",
        "data": base64.b64encode(b"x").decode(),
    }

    result = await server.download_attachment(attachment_id=9, bz=_fake_bz(att))

    assert result["mode"] == "saved"
    saved = os.path.realpath(result["path"])
    # The sanitized file must stay inside the target directory.
    assert saved.startswith(os.path.realpath(str(tmp_path)) + os.sep)
    assert ".." not in os.path.basename(saved)


@pytest.mark.asyncio
async def test_download_attachment_explicit_output_dir(tmp_path):
    server.download_dir = "/nonexistent-default-should-not-be-used"
    out = tmp_path / "custom"
    blob = b"\x00\x01"
    att = {
        "id": 10,
        "file_name": "data.bin",
        "content_type": "application/octet-stream",
        "data": base64.b64encode(blob).decode(),
    }

    result = await server.download_attachment(
        attachment_id=10, output_dir=str(out), bz=_fake_bz(att)
    )

    assert result["mode"] == "saved"
    assert os.path.dirname(result["path"]) == str(out)
    assert os.path.isfile(result["path"])


@pytest.mark.asyncio
async def test_download_attachment_delivery_save_forces_disk(tmp_path):
    server.download_dir = str(tmp_path)
    att = {
        "id": 11,
        "file_name": "note.txt",
        "content_type": "text/plain",  # would be inline under "auto"
        "data": base64.b64encode(b"hi").decode(),
    }

    result = await server.download_attachment(
        attachment_id=11, delivery="save", bz=_fake_bz(att)
    )

    assert result["mode"] == "saved"
    assert os.path.isfile(result["path"])


@pytest.mark.asyncio
async def test_download_attachment_delivery_inline_binary_base64(tmp_path):
    server.download_dir = str(tmp_path)
    blob = b"\x00\x01\x02\x03"
    b64 = base64.b64encode(blob).decode()
    att = {
        "id": 12,
        "file_name": "blob.bin",
        "content_type": "application/octet-stream",  # would be saved under "auto"
        "data": b64,
    }

    result = await server.download_attachment(
        attachment_id=12, delivery="inline", bz=_fake_bz(att)
    )

    assert result["mode"] == "base64"
    assert result["data_base64"] == b64
    assert base64.b64decode(result["data_base64"]) == blob
    assert os.listdir(tmp_path) == []  # nothing written


@pytest.mark.asyncio
async def test_download_attachment_delivery_inline_too_large_raises(tmp_path):
    server.download_dir = str(tmp_path)
    big = b"x" * (server.MAX_FORCED_INLINE_BYTES + 1)
    att = {
        "id": 13,
        "file_name": "huge.bin",
        "content_type": "application/octet-stream",
        "data": base64.b64encode(big).decode(),
    }

    with pytest.raises(ToolError, match="too large to return inline"):
        await server.download_attachment(
            attachment_id=13, delivery="inline", bz=_fake_bz(att)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, ""])
async def test_download_attachment_missing_data_raises(tmp_path, data):
    server.download_dir = str(tmp_path)
    att = {
        "id": 99,
        "file_name": "secret.txt",
        "content_type": "text/plain",
        "data": data,
    }

    with pytest.raises(ToolError, match="no downloadable data"):
        await server.download_attachment(attachment_id=99, bz=_fake_bz(att))

    # A missing-data attachment must never produce a file on disk.
    assert os.listdir(tmp_path) == []


@pytest.mark.asyncio
async def test_download_attachment_text_invalid_utf8_falls_back_to_base64(tmp_path):
    server.download_dir = str(tmp_path)
    # Latin-1 bytes mislabeled as text/plain; 0xff is not valid UTF-8.
    blob = b"caf\xe9 \xff\xfe"
    att = {
        "id": 55,
        "file_name": "mislabeled.txt",
        "content_type": "text/plain",
        "data": base64.b64encode(blob).decode(),
    }

    result = await server.download_attachment(
        attachment_id=55, delivery="inline", bz=_fake_bz(att)
    )

    # Strict decode fails, so we must return base64 rather than corrupted text.
    assert result["mode"] == "base64"
    assert base64.b64decode(result["data_base64"]) == blob
    assert "content" not in result


@pytest.mark.asyncio
async def test_download_attachment_unwritable_dir_raises(tmp_path):
    # Make output_dir's parent a regular file so os.makedirs fails with OSError.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir")
    att = {
        "id": 21,
        "file_name": "x.bin",
        "content_type": "application/octet-stream",
        "data": base64.b64encode(b"\x00\x01").decode(),
    }

    with pytest.raises(ToolError, match="Cannot create download directory"):
        await server.download_attachment(
            attachment_id=21,
            output_dir=str(blocker / "sub"),
            delivery="save",
            bz=_fake_bz(att),
        )


@pytest.mark.asyncio
async def test_download_attachment_private_refused_by_default(tmp_path):
    server.download_dir = str(tmp_path)
    att = {
        "id": 31,
        "file_name": "secret.txt",
        "content_type": "text/plain",
        "is_private": True,
        "data": base64.b64encode(b"top secret").decode(),
    }

    with pytest.raises(ToolError, match="is private"):
        await server.download_attachment(attachment_id=31, bz=_fake_bz(att))

    assert os.listdir(tmp_path) == []


@pytest.mark.asyncio
async def test_download_attachment_private_allowed_with_flag(tmp_path):
    server.download_dir = str(tmp_path)
    att = {
        "id": 32,
        "file_name": "secret.txt",
        "content_type": "text/plain",
        "is_private": True,
        "data": base64.b64encode(b"top secret").decode(),
    }

    result = await server.download_attachment(
        attachment_id=32, include_private=True, bz=_fake_bz(att)
    )

    assert result["mode"] == "text"
    assert result["content"] == "top secret"
    assert result["is_private"] is True


@pytest.mark.asyncio
async def test_download_attachment_int_flags_coerced_to_bool(tmp_path):
    # Bugzilla's REST API returns is_private/is_obsolete as 0/1 ints; they must
    # surface as real bools or FastMCP rejects the output schema.
    server.download_dir = str(tmp_path)
    att = {
        "id": 50,
        "file_name": "log.txt",
        "content_type": "text/plain",
        "size": 5,
        "is_private": 0,
        "is_obsolete": 1,
        "data": base64.b64encode(b"hello").decode(),
    }

    result = await server.download_attachment(attachment_id=50, bz=_fake_bz(att))

    assert result["is_private"] is False
    assert result["is_obsolete"] is True


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes only")
async def test_download_attachment_default_dir_is_owner_only(tmp_path):
    import stat

    default_dir = tmp_path / "mcp-bugzilla"
    server.download_dir = str(default_dir)
    att = {
        "id": 71,
        "file_name": "image.png",
        "content_type": "application/octet-stream",
        "data": base64.b64encode(b"\x89PNG").decode(),
    }

    # No output_dir -> default dir, which must be restricted to the owner.
    await server.download_attachment(
        attachment_id=71, delivery="save", bz=_fake_bz(att)
    )

    assert stat.S_IMODE(os.stat(default_dir).st_mode) == 0o700


@pytest.mark.asyncio
async def test_list_attachments_tool_passthrough():
    bz = AsyncMock()
    bz.list_attachments = AsyncMock(
        return_value=[{"id": 1, "file_name": "a.txt"}, {"id": 2, "file_name": "b.txt"}]
    )

    result = await server.list_attachments(bug_id=123, bz=bz)

    assert [a["id"] for a in result] == [1, 2]
    bz.list_attachments.assert_awaited_once_with(123)


@pytest.mark.asyncio
async def test_get_bug_flags_passthrough():
    bz = AsyncMock()
    bz.bug_flags = AsyncMock(
        return_value=[{"id": 6228688, "name": "needinfo", "status": "?"}]
    )
    result = await server.get_bug_flags(bug_id=123, bz=bz)
    bz.bug_flags.assert_awaited_once_with(123)
    assert result[0]["id"] == 6228688


@pytest.mark.asyncio
async def test_update_bug_flag_set_by_name():
    bz = AsyncMock()
    bz.update_bug = AsyncMock(return_value={"bugs": [{"id": 123}]})
    await server.update_bug_flag(
        bug_id=123, status="?", name="needinfo", requestee="dev@example.com", bz=bz
    )
    bz.update_bug.assert_awaited_once_with(
        123,
        {
            "flags": [
                {
                    "status": "?",
                    "name": "needinfo",
                    "requestee": "dev@example.com",
                    "new": True,
                }
            ]
        },
        "",
    )


@pytest.mark.asyncio
async def test_update_bug_flag_grant_by_name():
    bz = AsyncMock()
    bz.update_bug = AsyncMock(return_value={"bugs": [{"id": 123}]})
    await server.update_bug_flag(bug_id=123, status="+", name="blocker", bz=bz)
    bz.update_bug.assert_awaited_once_with(
        123,
        {
            "flags": [
                {
                    "status": "+",
                    "name": "blocker",
                    "new": True,
                }
            ]
        },
        "",
    )


@pytest.mark.asyncio
async def test_update_bug_flag_clear_by_id():
    bz = AsyncMock()
    bz.update_bug = AsyncMock(return_value={"bugs": [{"id": 123}]})
    await server.update_bug_flag(bug_id=123, status="X", flag_id=6228688, bz=bz)
    bz.update_bug.assert_awaited_once_with(
        123, {"flags": [{"status": "X", "id": 6228688}]}, ""
    )


@pytest.mark.asyncio
async def test_update_bug_flag_clear_by_name():
    bz = AsyncMock()
    bz.update_bug = AsyncMock(return_value={"bugs": [{"id": 123}]})
    await server.update_bug_flag(
        bug_id=123, status="X", name="needinfo", requestee="dev@example.com", bz=bz
    )
    bz.update_bug.assert_awaited_once_with(
        123,
        {
            "flags": [
                {"status": "X", "name": "needinfo", "requestee": "dev@example.com"}
            ]
        },
        "",
    )


@pytest.mark.asyncio
async def test_update_bug_flag_requires_name_or_id():
    bz = AsyncMock()
    with pytest.raises(ToolError, match="Provide 'name'"):
        await server.update_bug_flag(bug_id=123, status="?", bz=bz)
    bz.update_bug.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_bug_flag_rejects_both_name_and_id():
    bz = AsyncMock()
    with pytest.raises(ToolError, match="not both"):
        await server.update_bug_flag(
            bug_id=123, status="X", name="needinfo", flag_id=42, bz=bz
        )
    bz.update_bug.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_bug_flag_needinfo_requires_requestee():
    bz = AsyncMock()
    with pytest.raises(ToolError, match="requires a 'requestee'"):
        await server.update_bug_flag(bug_id=123, status="?", name="needinfo", bz=bz)
    bz.update_bug.assert_not_awaited()


_RAW = [
    {
        "count": 0,
        "id": 1,
        "creator": "bot@monitoring",
        "creator_id": 9,
        "text": "v1",
        "creation_time": "2025-01-01T00:00:00Z",
        "tags": [],
        "bug_id": 42,
        "is_private": False,
    },
    {
        "count": 1,
        "id": 2,
        "creator": "human@example.com",
        "creator_id": 3,
        "text": "real",
        "creation_time": "2025-02-01T00:00:00Z",
        "tags": [],
        "bug_id": 42,
        "is_private": False,
    },
    {
        "count": 2,
        "id": 3,
        "creator": "insider@example.com",
        "creator_id": 4,
        "text": "private internal note",
        "creation_time": "2025-03-01T00:00:00Z",
        "tags": [],
        "bug_id": 42,
        "is_private": True,
    },
]


@pytest.mark.asyncio
async def test_bug_comments_default_projection_drops_redundant_fields():
    bz = AsyncMock()
    bz.bug_comments = AsyncMock(return_value=[dict(c) for c in _RAW])
    out = await server.bug_comments(bug_id=42, bz=bz)
    assert set(out[0]) == {
        "count",
        "id",
        "creator",
        "creation_time",
        "text",
        "is_private",
    }
    assert "creator_id" not in out[0] and "bug_id" not in out[0]


@pytest.mark.asyncio
async def test_bug_comments_privacy_boundary_default_excludes_private():
    bz = AsyncMock()
    bz.bug_comments = AsyncMock(return_value=[dict(c) for c in _RAW])
    out = await server.bug_comments(bug_id=42, bz=bz)
    # The default is include_private_comments=False. We added a 3rd comment that is private.
    assert len(out) == 2
    assert all(c["is_private"] is False for c in out)


@pytest.mark.asyncio
async def test_bug_comments_privacy_boundary_override_includes_private():
    bz = AsyncMock()
    bz.bug_comments = AsyncMock(return_value=[dict(c) for c in _RAW])
    out = await server.bug_comments(bug_id=42, include_private_comments=True, bz=bz)
    # When True, all 3 comments (including the private one) should be returned
    assert len(out) == 3
    assert out[-1]["is_private"] is True
    assert out[-1]["creator"] == "insider@example.com"


@pytest.mark.asyncio
async def test_bug_comments_exclude_creators():
    bz = AsyncMock()
    bz.bug_comments = AsyncMock(return_value=[dict(c) for c in _RAW])
    out = await server.bug_comments(bug_id=42, exclude_creators="bot@monitoring", bz=bz)
    assert len(out) == 1 and out[0]["creator"] == "human@example.com"


@pytest.mark.asyncio
async def test_bug_comments_limit_keeps_most_recent():
    bz = AsyncMock()
    bz.bug_comments = AsyncMock(return_value=[dict(c) for c in _RAW])
    out = await server.bug_comments(bug_id=42, limit=1, include_fields=None, bz=bz)
    assert len(out) == 1 and out[0]["count"] == 1


@pytest.mark.asyncio
async def test_bug_comments_list_filters_each_bug_separately():
    bz = AsyncMock()
    bz.bugs_comments = AsyncMock(
        return_value=[
            {"bug_id": 1, "comments": _RAW},
            {"bug_id": 2, "comments": _RAW[1:]},
            {"bug_id": 3, "comments": _RAW[:1]},
        ]
    )
    out = await server.bug_comments(
        bug_id=[1, 2, 3],
        exclude_creators="bot@monitoring",
        limit=1,
        include_fields="text",
        bz=bz,
    )
    assert out == [
        {"bug_id": 1, "comments": [{"text": "real"}]},
        {"bug_id": 2, "comments": [{"text": "real"}]},
        {"bug_id": 3, "comments": []},  # nothing left, but still reported
    ]
    bz.bug_comments.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("include_private", [False, True])
async def test_bug_comments_list_privacy_boundary_applies_to_every_bug(include_private):
    bz = AsyncMock()
    bz.bugs_comments = AsyncMock(
        return_value=[
            {"bug_id": 1, "comments": _RAW},
            {"bug_id": 2, "comments": _RAW},
            {"bug_id": 3, "comments": _RAW[2:]},  # private comments only
        ]
    )
    # Private comments are hidden unless explicitly requested
    kwargs = {"include_private_comments": True} if include_private else {}
    out = await server.bug_comments(bug_id=[1, 2, 3], bz=bz, **kwargs)

    ids = {b["bug_id"]: [c["id"] for c in b["comments"]] for b in out}
    if include_private:
        assert ids == {1: [1, 2, 3], 2: [1, 2, 3], 3: [3]}
    else:
        assert ids == {1: [1, 2], 2: [1, 2], 3: []}


@pytest.mark.asyncio
async def test_bug_comments_one_item_list_keeps_list_format():
    bz = AsyncMock()
    bz.bugs_comments = AsyncMock(return_value=[{"bug_id": 1, "comments": []}])
    out = await server.bug_comments(bug_id=[1], bz=bz)
    assert out == [{"bug_id": 1, "comments": []}]


@pytest.mark.asyncio
async def test_bug_comments_empty_list_raises():
    bz = AsyncMock()
    with pytest.raises(ToolError, match="No bug IDs provided"):
        await server.bug_comments(bug_id=[], bz=bz)
    bz.bugs_comments.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [101, 102])
async def test_bug_comments_list_with_bad_id_hints_at_search(code):
    bz = AsyncMock()
    bz.bugs_comments.side_effect = BugzillaAPIError(
        404, {"code": code, "message": "Bad bug #5"}
    )
    with pytest.raises(ToolError) as exc:
        await server.bug_comments(bug_id=[1, 5, 1], bz=bz)
    message = str(exc.value)
    assert "Bad bug #5" in message
    assert 'query="bug_id=1,5", include_fields="id", limit=2' in message


@pytest.mark.asyncio
async def test_bug_comments_no_hint_for_single_id_or_other_errors():
    bz = AsyncMock()
    bz.bug_comments.side_effect = BugzillaAPIError(
        404, {"code": 101, "message": "Bug #5 does not exist."}
    )
    with pytest.raises(ToolError) as exc:
        await server.bug_comments(bug_id=5, bz=bz)
    assert "Hint" not in str(exc.value)

    bz.bugs_comments.side_effect = BugzillaAPIError(
        500, {"code": 32000, "message": "Internal error"}
    )
    with pytest.raises(ToolError) as exc:
        await server.bug_comments(bug_id=[1, 2], bz=bz)
    assert "Hint" not in str(exc.value)


_HIST = [
    {
        "when": "2026-01-01T00:00:00Z",
        "who": "bot@monitoring",
        "changes": [{"field_name": "summary", "added": "v2", "removed": "v1"}],
    },
    {
        "when": "2026-02-01T00:00:00Z",
        "who": "human@example.com",
        "changes": [
            {"field_name": "status", "added": "CLOSED", "removed": "NEW"},
            {"field_name": "resolution", "added": "RAWHIDE", "removed": ""},
            {"field_name": "cf_last_closed", "added": "2026-02-01", "removed": ""},
        ],
    },
    {
        "when": "2026-03-01T00:00:00Z",
        "who": "human@example.com",
        "changes": [
            {"field_name": "flagtypes.name", "added": "needinfo?", "removed": ""}
        ],
    },
]


@pytest.mark.asyncio
async def test_bug_history_changed_fields_keeps_only_matching_changes():
    bz = AsyncMock()
    bz.bug_history = AsyncMock(return_value=[dict(h) for h in _HIST])
    out = await server.bug_history(bug_id=42, changed_fields="status,resolution", bz=bz)
    # only the lifecycle event survives, and only its matching changes are kept
    assert len(out) == 1
    kept = {c["field_name"] for c in out[0]["changes"]}
    assert kept == {"status", "resolution"}  # cf_last_closed dropped


@pytest.mark.asyncio
async def test_bug_history_exclude_authors():
    bz = AsyncMock()
    bz.bug_history = AsyncMock(return_value=[dict(h) for h in _HIST])
    out = await server.bug_history(bug_id=42, exclude_authors="bot@monitoring", bz=bz)
    assert len(out) == 2
    assert all(h["who"] == "human@example.com" for h in out)


@pytest.mark.asyncio
async def test_bug_history_limit_keeps_most_recent():
    bz = AsyncMock()
    bz.bug_history = AsyncMock(return_value=[dict(h) for h in _HIST])
    out = await server.bug_history(bug_id=42, limit=1, bz=bz)
    assert len(out) == 1 and out[0]["when"] == "2026-03-01T00:00:00Z"  # newest


@pytest.mark.asyncio
async def test_bug_info_passes_field_selection_through():
    bz = AsyncMock()
    bz.bug_info = AsyncMock(return_value={"bugs": [{"id": 1}], "faults": []})
    await server.bug_info(
        bug_ids={1},
        include_fields="id,status,summary",
        exclude_fields="cc_detail",
        bz=bz,
    )
    bz.bug_info.assert_awaited_once_with(
        {1}, include_fields="id,status,summary", exclude_fields="cc_detail"
    )


@pytest.mark.asyncio
async def test_bug_info_defaults_to_full_response():
    bz = AsyncMock()
    bz.bug_info = AsyncMock(return_value={"bugs": [{"id": 1}], "faults": []})
    await server.bug_info(bug_ids={1}, bz=bz)
    bz.bug_info.assert_awaited_once_with({1}, include_fields=None, exclude_fields=None)


_ATT = [
    {
        "id": 1,
        "is_obsolete": 1,
        "is_patch": 1,
        "file_name": "old.patch",
        "creation_time": "2025-01-01T00:00:00Z",
    },
    {
        "id": 2,
        "is_obsolete": 0,
        "is_patch": 1,
        "file_name": "new.patch",
        "creation_time": "2025-02-01T00:00:00Z",
    },
    {
        "id": 3,
        "is_obsolete": 0,
        "is_patch": 0,
        "file_name": "build.log",
        "creation_time": "2025-03-01T00:00:00Z",
    },
]


@pytest.mark.asyncio
async def test_list_attachments_default_returns_all():
    bz = AsyncMock()
    bz.list_attachments = AsyncMock(return_value=[dict(a) for a in _ATT])
    out = await server.list_attachments(bug_id=42, bz=bz)
    assert [a["id"] for a in out] == [1, 2, 3]


@pytest.mark.asyncio
async def test_list_attachments_exclude_obsolete():
    bz = AsyncMock()
    bz.list_attachments = AsyncMock(return_value=[dict(a) for a in _ATT])
    out = await server.list_attachments(bug_id=42, exclude_obsolete=True, bz=bz)
    assert [a["id"] for a in out] == [2, 3]  # obsolete id 1 dropped


@pytest.mark.asyncio
async def test_list_attachments_patches_only():
    bz = AsyncMock()
    bz.list_attachments = AsyncMock(return_value=[dict(a) for a in _ATT])
    out = await server.list_attachments(bug_id=42, patches_only=True, bz=bz)
    assert [a["id"] for a in out] == [1, 2]  # non-patch log id 3 dropped


@pytest.mark.asyncio
async def test_list_attachments_limit_keeps_most_recent():
    bz = AsyncMock()
    bz.list_attachments = AsyncMock(return_value=[dict(a) for a in _ATT])
    out = await server.list_attachments(bug_id=42, limit=1, bz=bz)
    assert [a["id"] for a in out] == [3]  # newest kept, chronological order


@pytest.mark.asyncio
async def test_list_attachments_filters_compose():
    bz = AsyncMock()
    bz.list_attachments = AsyncMock(return_value=[dict(a) for a in _ATT])
    out = await server.list_attachments(
        bug_id=42, exclude_obsolete=True, patches_only=True, bz=bz
    )
    assert [a["id"] for a in out] == [2]  # only the non-obsolete patch


def _update_bz():
    """A stand-in Bugzilla client exposing only update_bug."""
    bz = AsyncMock()
    bz.update_bug = AsyncMock(return_value={"bugs": [{"id": 123}]})
    return bz


@pytest.mark.asyncio
async def test_update_bug_fields_no_reset_keys_by_default():
    """A normal update must not ship reset_* keys when the flags are False."""
    bz = _update_bz()

    await server.update_bug_fields(bug_id=123, priority="high", bz=bz)

    bz.update_bug.assert_awaited_once_with(123, {"priority": "high"}, "")


@pytest.mark.asyncio
async def test_update_bug_fields_reset_qa_contact():
    bz = _update_bz()

    await server.update_bug_fields(bug_id=123, reset_qa_contact=True, bz=bz)

    bz.update_bug.assert_awaited_once_with(123, {"reset_qa_contact": True}, "")


@pytest.mark.asyncio
async def test_update_bug_fields_reset_assigned_to():
    bz = _update_bz()

    await server.update_bug_fields(bug_id=123, reset_assigned_to=True, bz=bz)

    bz.update_bug.assert_awaited_once_with(123, {"reset_assigned_to": True}, "")


@pytest.mark.asyncio
async def test_update_bug_fields_reset_both_with_other_fields():
    bz = _update_bz()

    await server.update_bug_fields(
        bug_id=123,
        priority="high",
        reset_qa_contact=True,
        reset_assigned_to=True,
        comment="reset to defaults",
        bz=bz,
    )

    bz.update_bug.assert_awaited_once_with(
        123,
        {
            "priority": "high",
            "reset_qa_contact": True,
            "reset_assigned_to": True,
        },
        "reset to defaults",
    )


@pytest.mark.asyncio
async def test_update_bug_fields_bare_reset_is_valid():
    """A reset-only call must satisfy the 'at least one field' guard."""
    bz = _update_bz()

    await server.update_bug_fields(bug_id=123, reset_qa_contact=True, bz=bz)

    bz.update_bug.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_bug_fields_no_fields_raises():
    bz = _update_bz()

    with pytest.raises(ToolError, match="At least one field"):
        await server.update_bug_fields(bug_id=123, bz=bz)

    bz.update_bug.assert_not_awaited()


def _product_envelope():
    # Bugzilla's key is default_assigned_to, not default_assignee.
    return {
        "products": [
            {
                "id": 15,
                "name": "ProdX",
                "components": [
                    {
                        "name": "Release Notes",
                        "default_assigned_to": "dev@example.com",
                        "default_qa_contact": "qa@example.com",
                        "is_active": True,
                    }
                ],
            }
        ]
    }


def _product_bz(envelope=None):
    bz = AsyncMock()
    bz.get_product = AsyncMock(
        return_value=envelope if envelope is not None else _product_envelope()
    )
    return bz


@pytest.mark.asyncio
async def test_get_component_defaults_explicit_product():
    bz = _product_bz()

    result = await server.get_component_defaults(
        component="Release Notes", product="ProdX", bz=bz
    )

    assert result["default_qa_contact"] == "qa@example.com"
    assert result["default_assignee"] == "dev@example.com"
    assert result["is_active"] is True
    bz.get_product.assert_awaited_once()
    assert bz.get_product.await_args.args[0] == "ProdX"


@pytest.mark.asyncio
async def test_get_component_defaults_resolves_from_bug_id():
    bz = _product_bz()
    bz.bug_info = AsyncMock(
        return_value={"bugs": [{"product": "ProdX", "component": "Release Notes"}]}
    )

    result = await server.get_component_defaults(bug_id=42, bz=bz)

    assert result["product"] == "ProdX"
    assert result["component"] == "Release Notes"
    assert result["default_assignee"] == "dev@example.com"
    assert result["default_qa_contact"] == "qa@example.com"
    bz.bug_info.assert_awaited_once_with({42}, include_fields="product,component")


@pytest.mark.asyncio
async def test_get_component_defaults_explicit_product_wins_over_bug_id():
    """An explicit product/component must skip the bug lookup entirely."""
    bz = _product_bz()
    bz.bug_info = AsyncMock()

    result = await server.get_component_defaults(
        component="Release Notes", product="ProdX", bug_id=42, bz=bz
    )

    assert result["default_assignee"] == "dev@example.com"
    bz.bug_info.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_component_defaults_absent_defaults_are_none():
    """A component missing the default keys yields None, not KeyError."""
    bz = _product_bz({"products": [{"components": [{"name": "Release Notes"}]}]})

    result = await server.get_component_defaults(
        component="Release Notes", product="ProdX", bz=bz
    )

    assert result["default_assignee"] is None
    assert result["default_qa_contact"] is None
    assert result["is_active"] is None


@pytest.mark.asyncio
async def test_get_component_defaults_empty_string_defaults_are_none():
    """Bugzilla reports an unset contact as "", which must surface as None."""
    bz = _product_bz(
        {
            "products": [
                {
                    "components": [
                        {
                            "name": "Release Notes",
                            "default_assigned_to": "dev@example.com",
                            "default_qa_contact": "",
                            "is_active": False,
                        }
                    ]
                }
            ]
        }
    )

    result = await server.get_component_defaults(
        component="Release Notes", product="ProdX", bz=bz
    )

    assert result["default_qa_contact"] is None
    assert result["default_assignee"] == "dev@example.com"
    # False is a real value, not a missing one.
    assert result["is_active"] is False


@pytest.mark.asyncio
async def test_get_component_defaults_bug_not_found():
    bz = _product_bz()
    bz.bug_info = AsyncMock(return_value={"bugs": []})

    with pytest.raises(ToolError, match="Bug 42 not found"):
        await server.get_component_defaults(bug_id=42, bz=bz)

    bz.get_product.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_component_defaults_product_not_found():
    bz = _product_bz({"products": []})

    with pytest.raises(ToolError, match="Product 'Nope' not found"):
        await server.get_component_defaults(
            component="Release Notes", product="Nope", bz=bz
        )


@pytest.mark.asyncio
async def test_get_component_defaults_component_not_found():
    bz = _product_bz()

    with pytest.raises(ToolError, match="not found in product"):
        await server.get_component_defaults(
            component="Nonexistent", product="ProdX", bz=bz
        )


@pytest.mark.asyncio
async def test_get_component_defaults_requires_product_or_bug_id():
    bz = _product_bz()

    with pytest.raises(ToolError, match="product.*or.*bug_id"):
        await server.get_component_defaults(component="Release Notes", bz=bz)

    bz.get_product.assert_not_awaited()


@pytest.mark.asyncio
async def test_bugzilla_version_tool():
    bz = AsyncMock()
    bz.server_version = AsyncMock(return_value="5.0.4")

    result = await server.bugzilla_version(bz=bz)
    assert result == "5.0.4"
    bz.server_version.assert_awaited_once()


@pytest.mark.asyncio
async def test_bugzilla_version_tool_fails():
    bz = AsyncMock()
    bz.server_version = AsyncMock(side_effect=RuntimeError("Connection refused"))

    with pytest.raises(ToolError, match="Failed to fetch bugzilla version"):
        await server.bugzilla_version(bz=bz)


@pytest.mark.asyncio
async def test_mcp_server_info_redacts_secrets(monkeypatch):
    monkeypatch.setattr(
        server,
        "cli_args",
        Namespace(
            bugzilla_server="https://bugzilla.example.com",
            host="127.0.0.1",
            port=8000,
            transport="http",
            read_only=True,
            tool_search=False,
            bugzilla_auth_mode="query",
            mcp_auth_header="X-Bugzilla-Key",
            download_dir=None,
            bugzilla_api_key="secret-key",
            api_key="deprecated-secret",
            exclude=["summary=EMBARGOED"],
            some_future_option="unknown",
        ),
    )
    bz = AsyncMock()
    bz.server_version = AsyncMock(return_value="5.0.4")

    result = await server.mcp_server_info_resource(bz=bz)

    assert result["bugzilla_server"] == "https://bugzilla.example.com"
    assert result["host"] == "127.0.0.1"
    assert result["port"] == 8000
    assert result["transport"] == "http"
    assert result["read_only"] is True
    assert result["mcp_auth_header"] == "X-Bugzilla-Key"
    assert result["bugzilla_server_version"] == "5.0.4"
    assert "mcp_version" in result
    for key in ("bugzilla_api_key", "api_key", "exclude", "some_future_option"):
        assert key not in result
    for secret in ("secret-key", "deprecated-secret"):
        assert secret not in repr(result)


@pytest.mark.asyncio
async def test_mcp_server_info_version_failure(monkeypatch):
    monkeypatch.setattr(
        server,
        "cli_args",
        Namespace(bugzilla_server="https://bz", bugzilla_api_key="secret-key"),
    )
    bz = AsyncMock()
    bz.server_version = AsyncMock(side_effect=RuntimeError("down"))

    result = await server.mcp_server_info_resource(bz=bz)

    assert result["bugzilla_server"] == "https://bz"
    assert "bugzilla_server_version" not in result
    assert "bugzilla_api_key" not in result


@pytest.mark.asyncio
async def test_bugzilla_extensions_tool():
    bz = AsyncMock()
    bz.server_extensions = AsyncMock(return_value={"MockExtension": {}})

    result = await server.bugzilla_extensions(bz=bz)
    assert result == {"MockExtension": {}}
    bz.server_extensions.assert_awaited_once()


@pytest.mark.asyncio
async def test_bugzilla_extensions_tool_fails():
    bz = AsyncMock()
    bz.server_extensions = AsyncMock(side_effect=RuntimeError("Internal Server Error"))

    with pytest.raises(ToolError, match="Failed to fetch bugzilla extensions"):
        await server.bugzilla_extensions(bz=bz)


@pytest.mark.asyncio
async def test_bugzilla_time_tool():
    bz = AsyncMock()
    bz.server_time = AsyncMock(
        return_value={"tz_name": "UTC", "web_time": "2026-03-18T10:00:00Z"}
    )

    result = await server.bugzilla_time(bz=bz)
    assert result == {"tz_name": "UTC", "web_time": "2026-03-18T10:00:00Z"}
    bz.server_time.assert_awaited_once()


@pytest.mark.asyncio
async def test_bugzilla_time_tool_fails():
    bz = AsyncMock()
    bz.server_time = AsyncMock(side_effect=RuntimeError("Empty response body"))

    with pytest.raises(ToolError, match="Failed to fetch bugzilla time"):
        await server.bugzilla_time(bz=bz)


@pytest.mark.asyncio
async def test_bugzilla_parameters_tool():
    bz = AsyncMock()
    bz.server_parameters = AsyncMock(
        return_value={"urlbase": "http://mock", "maintainer": "admin@example.com"}
    )

    result = await server.bugzilla_parameters(bz=bz)
    assert result == {"urlbase": "http://mock", "maintainer": "admin@example.com"}
    bz.server_parameters.assert_awaited_once_with(names=None)


@pytest.mark.asyncio
async def test_bugzilla_parameters_tool_filtering():
    bz = AsyncMock()
    bz.server_parameters = AsyncMock(return_value={"urlbase": "http://mock"})

    result = await server.bugzilla_parameters(names=["urlbase"], bz=bz)
    assert result == {"urlbase": "http://mock"}
    bz.server_parameters.assert_awaited_once_with(names=["urlbase"])


@pytest.mark.asyncio
async def test_bugzilla_parameters_tool_fails():
    bz = AsyncMock()
    bz.server_parameters = AsyncMock(side_effect=RuntimeError("Forbidden"))

    with pytest.raises(ToolError, match="Failed to fetch bugzilla parameters"):
        await server.bugzilla_parameters(bz=bz)


def _search_bz():
    bz = AsyncMock()
    bz.search = AsyncMock(return_value={"bugs": [{"id": 1}]})
    return bz


def _sent_params(bz):
    """The (key, value) pairs bugs_search handed to Bugzilla.search."""
    (params,), _ = bz.search.await_args
    return params


_DEFAULTS = [
    ("include_fields", server.SEARCH_DEFAULT_FIELDS),
    ("limit", "50"),
]


@pytest.mark.asyncio
async def test_bugs_search_query_string_applies_defaults():
    bz = _search_bz()

    res = await server.bugs_search(
        "product=openSUSE&bug_status=NEW&bug_status=CONFIRMED",
        syntax="advanced",
        bz=bz,
    )

    assert res == {"bugs": [{"id": 1}]}
    assert _sent_params(bz) == [
        ("product", "openSUSE"),
        ("bug_status", "NEW"),
        ("bug_status", "CONFIRMED"),
        *_DEFAULTS,
    ]


@pytest.mark.asyncio
async def test_bugs_search_full_url_with_boolean_charts():
    bz = _search_bz()

    await server.bugs_search(
        "https://bugzilla.example.com/buglist.cgi?f1=cf_foo&o1=equals&v1=bar"
        "&j_top=OR&f2=short_desc&o2=substring&v2=crash",
        syntax="advanced",
        bz=bz,
    )

    assert _sent_params(bz) == [
        ("f1", "cf_foo"),
        ("o1", "equals"),
        ("v1", "bar"),
        ("j_top", "OR"),
        ("f2", "short_desc"),
        ("o2", "substring"),
        ("v2", "crash"),
        *_DEFAULTS,
    ]


@pytest.mark.asyncio
async def test_bugs_search_dict_with_lists():
    bz = _search_bz()

    await server.bugs_search(
        {"product": "openSUSE", "bug_status": ["NEW", "CONFIRMED"], "cf_foo": 3},
        syntax="advanced",
        bz=bz,
    )

    assert _sent_params(bz) == [
        ("product", "openSUSE"),
        ("bug_status", "NEW"),
        ("bug_status", "CONFIRMED"),
        ("cf_foo", "3"),
        *_DEFAULTS,
    ]


@pytest.mark.asyncio
async def test_bugs_search_query_values_beat_defaults():
    bz = _search_bz()

    await server.bugs_search(
        "product=Foo&include_fields=id,cf_foo&limit=10&offset=20&order=bug_id+DESC",
        syntax="advanced",
        bz=bz,
    )

    assert _sent_params(bz) == [
        ("product", "Foo"),
        ("include_fields", "id,cf_foo"),
        ("limit", "10"),
        ("offset", "20"),
        ("order", "bug_id DESC"),
    ]


@pytest.mark.asyncio
async def test_bugs_search_arguments_beat_query_values():
    bz = _search_bz()

    await server.bugs_search(
        "product=Foo&include_fields=id&limit=10&offset=20&order=bug_id",
        syntax="advanced",
        include_fields="id,summary",
        limit=5,
        offset=0,
        order="changeddate DESC",
        bz=bz,
    )

    assert _sent_params(bz) == [
        ("product", "Foo"),
        ("include_fields", "id,summary"),
        ("limit", "5"),
        ("offset", "0"),
        ("order", "changeddate DESC"),
    ]


@pytest.mark.asyncio
async def test_bugs_search_drops_credentials_before_logging(caplog, monkeypatch):
    monkeypatch.setattr(server.mcp_log, "propagate", True)  # mcp_log doesn't propagate
    bz = _search_bz()

    with caplog.at_level("INFO", logger=server.mcp_log.name):
        await server.bugs_search(
            "buglist.cgi?product=Foo&api_key=PASTED&columnlist=bug_status",
            syntax="advanced",
            bz=bz,
        )

    assert _sent_params(bz) == [("product", "Foo"), *_DEFAULTS]
    assert "PASTED" not in caplog.text


@pytest.mark.asyncio
async def test_bugs_search_rejects_unsupported_dict_values():
    bz = _search_bz()

    with pytest.raises(
        ToolError, match="Search failed: Unsupported value for 'product'"
    ):
        await server.bugs_search({"product": {"name": "Foo"}}, syntax="advanced", bz=bz)
    bz.search.assert_not_awaited()


@pytest.mark.asyncio
async def test_bugs_search_bugzilla_error_raises_tool_error():
    bz = _search_bz()
    bz.search = AsyncMock(side_effect=RuntimeError("Can't use cf_nope as a field name"))

    with pytest.raises(ToolError, match="Search failed: Can't use cf_nope"):
        await server.bugs_search("f1=cf_nope&o1=equals&v1=x", syntax="advanced", bz=bz)


@pytest.mark.asyncio
async def test_bugs_search_quick_is_default_and_applies_defaults():
    bz = _search_bz()
    bz.quicksearch = AsyncMock(return_value={"bugs": [{"id": 2}]})

    res = await server.bugs_search("product:openSUSE crash", bz=bz)

    assert res == {"bugs": [{"id": 2}]}
    bz.quicksearch.assert_awaited_once_with(
        "product:openSUSE crash", server.SEARCH_DEFAULT_FIELDS, 50, 0, "relevance"
    )
    bz.search.assert_not_awaited()


@pytest.mark.asyncio
async def test_bugs_search_quick_passes_arguments():
    bz = _search_bz()
    bz.quicksearch = AsyncMock(return_value={"bugs": []})

    await server.bugs_search(
        "status:NEW",
        syntax="quick",
        include_fields="id,summary",
        limit=5,
        offset=10,
        order="bug_id DESC",
        bz=bz,
    )

    bz.quicksearch.assert_awaited_once_with(
        "status:NEW", "id,summary", 5, 10, "bug_id DESC"
    )


@pytest.mark.asyncio
async def test_bugs_search_quick_rejects_dict_query():
    bz = _search_bz()
    bz.quicksearch = AsyncMock()

    with pytest.raises(ToolError, match='use syntax="advanced"'):
        await server.bugs_search({"product": "Foo"}, bz=bz)
    bz.quicksearch.assert_not_awaited()
    bz.search.assert_not_awaited()


@pytest.mark.asyncio
async def test_bugs_search_quick_bugzilla_error_raises_tool_error():
    bz = _search_bz()
    bz.quicksearch = AsyncMock(side_effect=RuntimeError("boom"))

    with pytest.raises(ToolError, match="Search failed: boom"):
        await server.bugs_search("crash", bz=bz)


@pytest.mark.asyncio
async def test_search_syntax_resource_returns_guide_and_both_references():
    doc = await server.search_syntax_resource(bz=AsyncMock())

    assert doc.startswith("# Choosing a Search Syntax")
    guide = doc.index('syntax="advanced"')
    quick = doc.index(server.QUICKSEARCH_SYNTAX_DOC)
    advanced = doc.index(server.ADVANCED_SEARCH_SYNTAX_DOC)
    assert guide < quick < advanced
