"""Bugzilla advanced search syntax reference documentation."""

ADVANCED_SEARCH_SYNTAX_DOC = """# Bugzilla Advanced Search Syntax Reference

Advanced search uses the same parameters as the Bugzilla web UI (`buglist.cgi`).
Pass them to `bugs_search` with `syntax="advanced"`, as a query string
(`product=openSUSE&bug_status=NEW`), a full buglist.cgi / query.cgi URL, or a dict
(`{"product": "openSUSE", "bug_status": ["NEW", "CONFIRMED"]}`).
Unlike Quicksearch, there is **no default status filter**: add `bug_status=__open__`
to get open bugs only.

## Plain Field Parameters
- `field=value` matches bugs whose field equals the value.
- **Same key repeated = OR**: `bug_status=NEW&bug_status=CONFIRMED`
  (in a dict: `{"bug_status": ["NEW", "CONFIRMED"]}`).
- **Different keys = AND**: `product=openSUSE&component=Kernel`.
- Status shortcuts: `bug_status=__open__`, `bug_status=__closed__`, `bug_status=__all__`.
- Common keys: `product`, `component`, `version`, `target_milestone`, `bug_status`,
  `resolution`, `priority`, `bug_severity`, `op_sys`, `rep_platform`, `keywords`,
  `assigned_to`, `reporter`, `qa_contact`, `bug_id` (comma-separated list).

## Boolean Charts (`fN` / `oN` / `vN`)
Each chart is one condition: `fN` is the field, `oN` the operator, `vN` the value.
Number charts from 1; gaps in the numbering are allowed.
- Charts are ANDed. Add `j_top=OR` to OR the top-level charts instead.
- `nN=1` negates chart N.
- Brackets: `fN=OP` opens a group and `fM=CP` closes it; the charts in between form
  one condition. `jN=OR` on the `OP` chart ORs the charts inside the group.

## Field Names (for `fN`)
Charts use Bugzilla's internal field names:

| Field | Meaning |
| :--- | :--- |
| `bug_id`, `alias` | Bug number, alias |
| `short_desc` | Summary |
| `longdesc` | Comment text |
| `commenter` | Someone who commented |
| `bug_status`, `resolution` | Status, resolution |
| `product`, `component`, `version`, `target_milestone` | Classification |
| `priority`, `bug_severity` | Priority, severity |
| `assigned_to`, `reporter`, `qa_contact`, `cc` | People (login / email) |
| `keywords`, `status_whiteboard` | Keywords, whiteboard |
| `creation_ts`, `delta_ts` | Created, last changed |
| `dependson`, `blocked` | Depends on, blocks |
| `flagtypes.name` | Flags, e.g. `review?` |
| `cf_*` | Custom fields, e.g. `cf_foo` |

If unsure of a field name, build the search in the web UI and copy the resulting URL.

## Operators (for `oN`)
| Operator | Matches when the field... |
| :--- | :--- |
| `equals`, `notequals` | is / is not exactly the value |
| `anyexact` | is exactly one of a comma-separated list |
| `substring`, `casesubstring`, `notsubstring` | contains / contains (case-sensitive) / does not contain |
| `anywordssubstr`, `allwordssubstr`, `nowordssubstr` | contains any / all / none of the words as substrings |
| `anywords`, `allwords`, `nowords` | contains any / all / none of the words as whole words |
| `regexp`, `notregexp` | matches / does not match a regular expression |
| `lessthan`, `lessthaneq`, `greaterthan`, `greaterthaneq` | compares as a number or date |
| `isempty`, `isnotempty` | is empty / is not empty (leave `vN` blank) |
| `changedbefore`, `changedafter` | was changed before / after a date |
| `changedfrom`, `changedto` | was changed from / to the value |
| `changedby` | was changed by a user |
| `matches`, `notmatches` | full-text search; use with the field `content` |

## Dates
Date values (`creation_ts`, `delta_ts`, date custom fields, `changedbefore`/`changedafter`)
accept:
- absolute dates: `2026-12-01` or `2026-12-01 10:00:00`
- `now`
- relative offsets: `-24h`, `-7d`, `-2w`, `-1m`, `-1y` (hours, days, weeks, months, years ago)

## Examples
- Open bugs in a product, newest first:
  `product=openSUSE&bug_status=__open__` with `order="bug_id DESC"`
- Custom field equals a value: `f1=cf_foo&o1=equals&v1=bar`
- Custom field not set: `f1=cf_foo&o1=isempty&v1=`
- Summary contains "crash" OR "panic":
  `f1=short_desc&o1=substring&v1=crash&f2=short_desc&o2=substring&v2=panic&j_top=OR`
- Created in the last 7 days: `f1=creation_ts&o1=greaterthan&v1=-7d`
- Changed in the last 24 hours: `f1=delta_ts&o1=greaterthan&v1=-24h`
- Status was ever changed to RESOLVED: `f1=bug_status&o1=changedto&v1=RESOLVED`
- Open AND (summary contains "crash" OR keyword "regression"):
  `bug_status=__open__&f1=OP&j1=OR&f2=short_desc&o2=substring&v2=crash&f3=keywords&o3=substring&v3=regression&f4=CP`
- Summary does NOT contain "test": `f1=short_desc&o1=substring&v1=test&n1=1`

## Result Shaping
Use the `include_fields`, `limit`, `offset` and `order` arguments of `bugs_search`;
they override the same keys in the query. `order` takes column names such as
`bug_id DESC` or `changeddate DESC`.
"""
