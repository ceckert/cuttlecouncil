"""Publish one advisory GitHub review pinned to an exact PR revision."""

import hashlib
import json
import re
import tempfile
import time
from typing import NamedTuple

import review as r

# Only the narrow review surface has equivalent GraphQL operations.
_REVIEW_PATH = re.compile(
    r"repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pulls/([1-9][0-9]*)(/reviews(?:\?per_page=100)?)?"
)
_CHECK_PATH = re.compile(
    r"repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/commits/([a-f0-9]{40})/check-runs\?per_page=100"
)
_rest_reset = 0


def api(path, body=None, paginate=False, *, timeout=45):
    match = _REVIEW_PATH.fullmatch(path)
    checks = _CHECK_PATH.fullmatch(path)
    if not match and not checks and path != "user":
        return _cli(path, body, paginate, timeout=timeout)
    suffix = match[4] if match else None
    if paginate != (bool(checks) or suffix == "/reviews?per_page=100") or (
        body is not None
    ) != (suffix == "/reviews"):
        raise r.Failure("invalid review operation")
    if time.time() >= _rest_reset:
        pages = []
        for page in range(1, 101):
            result = _rest(path if page == 1 else path + f"&page={page}", body, timeout)
            if result is None:
                # Discard even complete earlier pages. Restart receipt lookup.
                break
            value, more = result
            if not paginate:
                return value
            if not isinstance(value, dict if checks else list):
                raise r.Failure("invalid review page")
            pages.append(value)
            if not more:
                return pages
        else:
            raise r.Failure("too many review pages")
    try:
        if checks:
            return _checks(checks, timeout)
        return _fallback(match, body, timeout)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise r.Failure("invalid GraphQL review response") from None


class InlineRejected(r.Failure):
    """GitHub definitively rejected the proposed inline locations."""


def inline_error(data):
    # 422 also covers spam and unrelated validation failures. Require a
    # location-specific error for every reported failure. Never log its text.
    errors = data.get("errors") if isinstance(data, dict) else None
    if not isinstance(errors, list) or not errors:
        return False
    for error in errors:
        if isinstance(error, dict):
            if (
                error.get("resource") in ("PullRequestReviewComment", "PullRequestReviewThread")
                and error.get("field") in ("line", "path", "position", "side", "diff_hunk")
                and error.get("code") == "invalid"
            ):
                continue
            error = error.get("message")
        if not isinstance(error, str) or not re.search(
            r"\b(?:line|path|position|side|diff[ _]hunk)\b (?:must be (?:part of|in) the diff|"
            r"is (?:invalid|not (?:part of|in) the diff)|could not be resolved|"
            r"can't be blank|does not exist in the diff)\b", error, re.I
        ):
            return False
    return True


def added_lines(patch):
    """Only complete GitHub hunks can authorize a RIGHT-side inline comment."""
    if not isinstance(patch, str):
        return set()
    added = set()
    old = new = line = 0
    for row in patch.removesuffix("\n").split("\n"):
        header = re.fullmatch(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*", row)
        if header:
            if old or new:
                return set()
            old, line, new = int(header[1] or 1), int(header[2]), int(header[3] or 1)
            continue
        if row == "\\ No newline at end of file":
            continue
        if not row or row[0] not in "+- ":
            return set()
        if row[0] == "+":
            added.add(line)
        if row[0] != "-":
            new -= 1
            line += 1
        if row[0] != "+":
            old -= 1
        if min(old, new) < 0:
            return set()
    return set() if old or new else added


def github_anchors(endpoint, inline):
    """Read only candidate files' hunks. Unavailable locations stay in the digest."""
    paths = {item["path"] for item in inline}
    anchors = set()
    deadline = time.monotonic() + 15
    try:
        for page in range(1, 31):
            remaining = deadline - time.monotonic()
            if not paths or remaining <= 0 or time.time() < _rest_reset:
                break
            path = endpoint + "/files?per_page=100"
            result = _rest(path if page == 1 else f"{path}&page={page}", None, remaining)
            if result is None:
                break
            files, more = result
            if not isinstance(files, list):
                break
            for entry in files:
                name = entry.get("filename")
                if name in paths:
                    paths.remove(name)
                    lines = added_lines(entry.get("patch"))
                    anchors.update(
                        (name, item["line"]) for item in inline
                        if item["path"] == name and item["line"] in lines
                    )
            if not more:
                break
    except (r.Failure, OSError, ValueError, TypeError, AttributeError):
        return set()
    return anchors


def _rest(path, body, timeout):
    """Only a definite primary-limit rejection can switch a write to GraphQL."""
    global _rest_reset
    args = ["gh", "api", "--hostname", "github.com", path, "--include"]
    if body is not None:
        args += ["--method", "POST", "--input", "-"]
    code, raw = r.run(
        args,
        env=r.environment(),
        data=json.dumps(body).encode() if body else b"",
        timeout=timeout,
        with_status=True,
    )
    head, sep, payload = raw.replace(b"\r\n", b"\n").partition(b"\n\n")
    status = re.match(rb"HTTP/[0-9.]+ (\d{3})\b", head)
    if not sep or not status:
        raise r.Failure("missing GitHub response headers")
    headers = {}
    for row in head.split(b"\n")[1:]:
        field, _, value = row.partition(b":")
        headers[field.lower()] = value.strip()
    try:
        data = json.loads(payload)
    except ValueError:
        raise r.Failure("invalid GitHub response") from None
    if code or not status[1].startswith(b"2"):
        reset = headers.get(b"x-ratelimit-reset", b"")
        if (
            code == 1
            and status[1] in (b"403", b"429")
            and headers.get(b"x-ratelimit-resource") == b"core"
            and headers.get(b"x-ratelimit-remaining") == b"0"
            and b"retry-after" not in headers
            and re.fullmatch(rb"[0-9]{1,12}", reset)
            and int(reset) > time.time()
            and isinstance(data, dict)
            and str(data.get("message", "")).startswith("API rate limit exceeded for ")
        ):
            _rest_reset = int(reset)
            return None
        if (
            code == 1 and status[1] == b"422" and "retry-after" not in headers
            and body and body.get("comments") and path.endswith("/reviews")
            and inline_error(data)
        ):
            raise InlineRejected("GitHub rejected inline locations")
        raise r.Failure("GitHub REST request failed")
    return data, b'rel="next"' in headers.get(b"link", b"")


_REVIEW_FIELDS = "fullDatabaseId state url body author { login } commit { oid }"
_PR_FIELDS = """id number state isDraft headRefOid baseRefOid author { login }
    headRepository { nameWithOwner } baseRepository { nameWithOwner }"""


def _graphql(query, variables, timeout):
    answer = _cli("graphql", dict(query=query, variables=variables), timeout=timeout)
    if answer.get("errors") or not isinstance(answer.get("data"), dict):
        raise r.Failure("GitHub GraphQL request failed")
    return answer["data"]


def _review(node):
    return dict(
        id=int(node["fullDatabaseId"]),
        state=node["state"],
        user=node["author"],
        commit_id=(node["commit"] or {}).get("oid"),
        body=node["body"],
        html_url=node["url"],
    )


def _checks(match, timeout):
    owner, name, oid = match.groups()
    query = """query($owner:String!, $name:String!, $oid:GitObjectID!, $cursor:String) {
      repository(owner:$owner,name:$name) {
        object(oid:$oid) { ... on Commit {
          oid statusCheckRollup { contexts(first:100,after:$cursor) {
            pageInfo { hasNextPage endCursor }
            nodes { __typename ... on CheckRun {
              name title summary externalId conclusion checkSuite { app { databaseId } }
            } }
          } }
        } }
      }
    }"""
    variables = dict(owner=owner, name=name, oid=oid)
    pages = []
    seen = set()
    for _ in range(100):
        node = _graphql(query, variables, timeout)["repository"]["object"]
        if node["oid"] != oid:
            raise r.Failure("unexpected check revision")
        rollup = node["statusCheckRollup"]
        if rollup is None and not pages:
            return []
        connection = rollup["contexts"]
        runs = []
        for run in connection["nodes"]:
            if run["__typename"] == "StatusContext":
                continue
            if run["__typename"] != "CheckRun":
                raise r.Failure("unknown check context")
            app = (run["checkSuite"] or {}).get("app")
            runs.append(
                dict(
                    name=run["name"],
                    external_id=run["externalId"],
                    app=dict(id=app["databaseId"]) if app else None,
                    output=dict(title=run["title"], summary=run["summary"]),
                    conclusion=run["conclusion"].lower() if run["conclusion"] else None,
                )
            )
        pages.append(dict(check_runs=runs))
        if not _advance(connection, variables, seen):
            return pages
    raise r.Failure("too many check pages")


def _advance(connection, variables, seen):
    info = connection["pageInfo"]
    if info["hasNextPage"] is False:
        return False
    cursor = info["endCursor"]
    if (
        info["hasNextPage"] is not True
        or not isinstance(cursor, str)
        or not cursor
        or cursor in seen
    ):
        raise r.Failure("incomplete GraphQL pagination")
    seen.add(cursor)
    variables["cursor"] = cursor
    return True


def _fallback(match, body, timeout):
    if not match:
        return _graphql("query { viewer { login } }", {}, timeout)["viewer"]
    owner, name, number, suffix = match.groups()
    variables = dict(owner=owner, name=name, number=int(number))
    params = "$owner:String!, $name:String!, $number:Int!"
    fields = _PR_FIELDS
    if suffix:
        params += ", $cursor:String"
        fields += (
            " reviews(first:100, after:$cursor) { pageInfo { hasNextPage endCursor } nodes { "
            + _REVIEW_FIELDS
            + " } }"
        )
    query = (
        "query("
        + params
        + ") { viewer { login } repository(owner:$owner,name:$name) { "
        "pullRequest(number:$number) { " + fields + " } } }"
    )
    pages = []
    seen = set()
    for _ in range(100):
        data = _graphql(query, variables, timeout)
        node = data["repository"]["pullRequest"]
        if (
            node["number"] != int(number)
            or node["baseRepository"]["nameWithOwner"] != owner + "/" + name
        ):
            raise r.Failure("unexpected GraphQL pull request")
        if not suffix:
            return dict(
                state="open" if node["state"] == "OPEN" else "closed",
                draft=node["isDraft"],
                number=node["number"],
                user=node["author"],
                head=dict(
                    sha=node["headRefOid"],
                    repo=(
                        dict(full_name=node["headRepository"]["nameWithOwner"])
                        if node["headRepository"]
                        else None
                    ),
                ),
                base=dict(
                    sha=node["baseRefOid"], repo=dict(full_name=owner + "/" + name)
                ),
            )
        connection = node["reviews"]
        if not isinstance(connection["nodes"], list):
            raise r.Failure("missing review nodes")
        pages.append([_review(x) for x in connection["nodes"]])
        if not _advance(connection, variables, seen):
            break
    else:
        raise r.Failure("too many review pages")
    if body is None:
        return pages

    # Recheck receipts and the live PR even when REST failed at the POST itself.
    author = data["viewer"]["login"]
    sha = body["commit_id"]
    if (
        not author
        or node["author"]["login"] != author
        or node["isDraft"] is not False
        or node["state"] != "OPEN"
        or not node["headRepository"]
        or node["headRepository"]["nameWithOwner"] != owner + "/" + name
        or node["headRefOid"] != sha
        or not re.fullmatch("[0-9a-f]{40}", sha)
        or body["event"] != "COMMENT"
        or f"<!-- pr-supervisor:v1:{sha} -->" not in body["body"]
    ):
        raise r.Failure("review is no longer eligible")
    if existing := receipt(pages, author, sha):
        return existing
    values = dict(
        pullRequestId=node["id"], commitOID=sha, event="COMMENT", body=body["body"]
    )
    if body.get("comments"):
        values["threads"] = body["comments"]
    result = _graphql(
        "mutation($input:AddPullRequestReviewInput!){ addPullRequestReview(input:$input) { pullRequestReview { "
        + _REVIEW_FIELDS
        + " } } }",
        dict(input=values),
        timeout,
    )
    review = _review(result["addPullRequestReview"]["pullRequestReview"])
    if not receipt([[review]], author, sha) or not review["html_url"]:
        raise r.Failure("unconfirmed GraphQL review")
    return review


def _cli(path, body=None, paginate=False, *, timeout=45):
    args = ["gh", "api", "--hostname", "github.com", path]
    if paginate:
        args += ["--paginate", "--slurp"]
    if body:
        args += ["--method", "POST", "--input", "-"]
    raw, _ = r.run(
        args,
        env=r.environment(),
        data=json.dumps(body).encode() if body else b"",
        timeout=timeout,
    )
    return json.loads(raw)


class InvalidLocation(r.Failure):
    """The answer refers to a line outside this review's patch."""


class UnverifiedEvidence(r.Failure):
    """Only a separately verified answer covering the same lines can recover."""

    def __init__(self, message, locations=()):
        super().__init__(message)
        self.locations = frozenset(locations)

    def check_replacement(self, findings):
        if not self.locations.issubset({(f["path"], f["line"]) for f in findings}):
            raise UnconfirmedCitation(
                "retry did not confirm all cited lines", self.locations
            )


class QuoteMismatch(UnverifiedEvidence):
    """Every location is visible, but at least one quote failed verification."""


class UnconfirmedCitation(UnverifiedEvidence):
    """A well-formed independent answer omitted at least one target."""


def verify_evidence(findings, lines):
    """Check all quotes before deduplication. Never persist a quote."""
    locations = set()
    mismatch = False
    for item in findings:
        if not isinstance(item, dict):
            raise UnverifiedEvidence("missing finding evidence")
        path, line = item.get("path"), item.get("line")
        if (
            not isinstance(path, str)
            or type(line) is not int
            or (path, line) not in lines
        ):
            raise UnverifiedEvidence("finding outside the reviewed lines")
        locations.add((path, line))
        text = lines[path, line].strip()
        excerpt = item.get("evidence")
        quote = excerpt.strip() if isinstance(excerpt, str) else ""
        if (
            not quote
            or len(quote) > 120
            or len(quote) < min(8, len(text))
            or quote not in text
        ):
            mismatch = True
    if mismatch:
        raise QuoteMismatch(
            "finding evidence does not match the reviewed line", locations
        )


def validate(findings, anchors, *, unique=True):
    seen = set()
    trusted = []
    for item in findings:
        path, line = item["path"], item["line"]
        severity = item["severity"]
        detail = item["detail"]
        if (
            type(line) is not int
            or not isinstance(path, str)
            or (path, line) not in anchors
        ):
            raise InvalidLocation("finding failed location or text checks")
        if (
            severity not in ("P0", "P1", "P2", "P3")
            or not isinstance(detail, str)
            or not 20 <= len(detail.strip()) <= 1400
            or re.search(
                r"(?i)https?://|www\.|(?:^|[^A-Za-z0-9_])@[A-Za-z0-9]|<\s*(?:img|script|!--)|\]\s*\(",
                detail,
            )
        ):
            raise r.Failure("finding failed location or text checks")
        if not unique or (path, line) not in seen:
            trusted.append(
                dict(
                    path=path,
                    line=line,
                    severity=severity,
                    detail=" ".join(r.clean(detail).split()),
                )
            )
            seen.add((path, line))
    return trusted


def pass_summary(job):
    """Count completed role/chunk pairs, including answers served from cache."""
    skipped = job.get("skipped", [])
    if not skipped:
        return ""
    done = len(job["reviewers"])
    total = done + len(skipped)
    # Only fixed vocabulary may cross the publication boundary.
    names = {k: k for k in ("correctness", "regression", "resilience")}
    roles = sorted({names.get(item.get("role"), "extra") for item in skipped})
    if any(item.get("reason") == "unconfirmed citations" for item in skipped):
        return (
            f"Partial review · {done}/{total} passes completed · "
            f"incomplete {', '.join(roles)} · unconfirmed citations withheld"
        )
    return (
        f"Partial review · {done}/{total} passes completed · skipped {', '.join(roles)}"
    )


def prior_receipts(pages, author):
    """Only trust the PR author's head-pinned advisory reviews."""
    for page in pages:
        for review in page:
            sha = review.get("commit_id") or ""
            if (
                (review.get("user") or {}).get("login") == author
                and review.get("state") == "COMMENTED"
                and re.fullmatch("[0-9a-f]{40}", sha)
                and f"<!-- pr-supervisor:v1:{sha} -->" in (review.get("body") or "")
            ):
                yield review


def receipt(pages, author, sha):
    return next(
        (r for r in prior_receipts(pages, author) if r["commit_id"] == sha), None
    )


INLINE_LIMIT = 3
SUMMARY_BYTES = 55_000


def _words(text):
    # Match both field spellings and prose such as "handed off".
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return " ".join(re.findall("[a-z0-9]+", split.casefold()))


def _missed_flag(detail, fields):
    """Require a shared omitted flag and an explicit false result."""
    words = _words(detail)
    # Separate an expected result ("should return true") from an actual one.
    observed = re.sub(r"\binstead of returning true\b", "expected true", words)
    actual = re.sub(
        r"\b(?:should|must|to|would|could|can) return (?:true|false)\b", "", observed
    )
    results = re.findall(
        r"\b(?:returns?|returning|yields?|evaluates? to) (true|false)\b", actual
    )
    if set(results) != {"false"} or re.search(
        r"\b(?:panic|crash|race|nil|deadlock)\w*|"
        r"\b(?:never|not|instead of|doesn t|didn t|won t) (?:return|yield|evaluate)\w*\b",
        observed,
    ):
        return None
    return _single_flag(words, fields)


def _single_flag(words, fields):
    mentioned = []
    for field in fields:
        name = _words(field)
        if not name or len(name) > 96:
            return None
        pattern = r"\b" + re.escape(name) + r"\b"
        if re.search(pattern, words):
            if (
                len(name) < 4
                or re.search(r"\b(?:without|not|no) " + pattern, words)
                or re.search(
                    pattern + r" (?:is |was |being )?(?:set to |equals )?"
                    r"(?:false|not|unset|disabled|absent)\b",
                    words,
                )
            ):
                return None
            mentioned.append(field)
    return mentioned[0] if len(mentioned) == 1 else None


# Require an asserted error about the flag-qualified receiver. A bare
# omission can be deliberate, and another sentence may qualify the claim.
_ERROR_WORD = r"(?:incorrectly|wrongly|mistakenly|erroneously|unexpectedly)"
_OMISSION = re.compile(
    rf"(?:(?:is|are|gets?|was|were) )?{_ERROR_WORD} "
    r"(?:left out|filtered out|skipped|omitted|excluded|hidden|disappears?"
    r"|marked (?:as )?ineligible)"
    r"(?: (?:from|of) (?:the )?(?:[a-z0-9]+ ){0,2}"
    r"(?:queue|list|board|view|results|output|display|report))?"
)
_ACTIVE_OMISSION = re.compile(
    rf"(?:the caller|this (?:check|call|predicate)) {_ERROR_WORD} "
    r"(?:skips|omits|excludes|hides|leaves out|filters out) "
)


def _omitted_subject(detail, fields, receiver):
    """Require the omitted flag to qualify the actual Go receiver type."""
    if not re.fullmatch(r"[A-Za-z0-9_\x60 -]+\.?", detail.strip()):
        return None
    words = _words(detail)
    flag = _single_flag(words, fields)
    if not flag:
        return None
    subject = re.escape(_words(flag) + " " + _words(receiver))
    noun = rf"(?:an? |the )?{subject}s?"
    if active := _ACTIVE_OMISSION.match(words):
        return flag if re.fullmatch(noun, words[active.end() :]) else None
    prefix = re.match(noun + " ", words)
    if prefix and _OMISSION.fullmatch(words[prefix.end() :]):
        return flag
    return None


def _structured_omission(detail, fields, receiver):
    """Match the same explicit input, missing check and dropped receiver."""
    parts = semantics(detail)
    if not parts["trigger"]:
        return None
    trigger, expected, cause, effect = map(_words, parts.values())
    flag = _single_flag(_words(detail), fields)
    if not flag:
        return None
    name = re.escape(_words(flag))
    assignment = r"(?:\s+(?:is |set to |is set to )?|\s*={1,2}\s*)"
    raw_trigger = parts["trigger"].replace(chr(96), "").lower()
    # Keep identifier boundaries here, so two compound fields with the
    # same suffix cannot masquerade as the same false input.
    negative = re.search(r"\b(\w+)" + assignment + r"false\b", raw_trigger)
    if (
        not negative
        or sorted(re.findall(r"\b(?:true|false)\b", trigger)) != ["false", "true"]
        or "!" in raw_trigger
        or not re.search(
            r"\b" + re.escape(flag.lower()) + assignment + r"true\b", raw_trigger
        )
        or not re.search(r"\breturn true\b", expected)
        or not re.search(r"\bignores? (?:\w+ )?" + name + r"\b", cause)
        or re.search(
            r"\b(?:not|never|without|no|or|panic|crash|race|nil|doesn t)\b",
            trigger + " " + cause,
        )
        or re.search(r"\b(?:not|never|false)\b", expected)
        or re.search(r"\btrue\b", cause)
    ):
        return None
    subject = name + " " + re.escape(_words(receiver)) + r"s?"
    condition = r"(?: that (?:are|is) not " + re.escape(negative[1]) + r")?"
    if re.match(
        rf"(?:an? |the )?{subject}{condition} (?:is|are) "
        r"(?:treated as open and |silently )?(?:excluded|omitted|skipped|hidden)\b",
        effect,
    ):
        return flag, negative[1]
    return None


def consolidate(findings, links, verified):
    """Group one-to-one caller/definition matches without touching pass evidence."""
    targets = {}
    for site, (anchor, fields, receiver) in links.items():
        if site not in verified or anchor not in verified:
            continue
        flag = _missed_flag(findings[anchor]["detail"], fields)
        caller = findings[site]["detail"]
        omission = _structured_omission(findings[anchor]["detail"], fields, receiver)
        if (
            flag
            and (
                flag == _missed_flag(caller, fields)
                or flag == _omitted_subject(caller, fields, receiver)
            )
        ) or (omission and omission == _structured_omission(caller, fields, receiver)):
            targets.setdefault(anchor, []).append(site)
    result = findings.copy()
    for anchor, sites in targets.items():
        if len(sites) != 1:
            continue
        site = sites[0]
        primary, secondary = anchor, site
        if findings[site]["severity"] < findings[anchor]["severity"]:
            primary, secondary = site, anchor
        result[primary] = dict(findings[primary], related=result.pop(secondary))
    return list(result.values())


def semantics(detail):
    """Keep legacy or ambiguous prose opaque. Never infer missing facts."""
    fields = ("trigger", "requirement", "mechanism", "consequence")
    unknown = dict.fromkeys(fields)
    if not detail.startswith("When "):
        return unknown
    tail = detail[5:]
    parts = []
    for marker in (". Expected ", ". Instead ", ". Impact ", ". Fix "):
        if tail.count(marker) != 1:
            return unknown
        part, tail = tail.split(marker)
        if not part.strip() or not tail.strip():
            return unknown
        parts.append(part)
    return dict(zip(fields, parts, strict=True))


def defect_report(claims, links):
    """Group only equivalent claims, and keep original pass evidence private."""
    groups = {}
    locations = {}
    for item, row, checked in claims:
        loc = item["path"], item["line"]
        fields = semantics(item["detail"])
        # Same defect with different remediation advice or priority.
        identity = tuple(fields.values()) if fields["trigger"] else (item["detail"],)
        key = loc, identity
        if key not in groups:
            groups[key] = dict(item=item, fields=fields, members=[], verified=True)
            locations.setdefault(loc, []).append(key)
        group = groups[key]
        group["members"].append((row["id"], row["evidence"]))
        group["verified"] &= checked
        if item["severity"] < group["item"]["severity"]:
            group["item"] = item

    # Cross-chunk inference is safe only for unambiguous verified endpoints.
    single = {loc: keys[0] for loc, keys in locations.items() if len(keys) == 1}
    verified = {loc for loc, key in single.items() if groups[key]["verified"]}
    paired = consolidate(
        {loc: groups[k]["item"] for loc, k in single.items()}, links, verified
    )
    merged = {}
    secondary = set()
    for item in paired:
        if other := item.get("related"):
            key = single[item["path"], item["line"]]
            related = single[other["path"], other["line"]]
            merged[key] = related
            secondary.add(related)

    report, defects = [], []
    for key, group in groups.items():
        if key in secondary:
            continue
        keys = [key]
        item = group["item"]
        if key in merged:
            keys.append(merged[key])
            item = dict(item, related=groups[merged[key]]["item"])
        members = [m for k in keys for m in groups[k]["members"]]
        report.append(item)
        defects.append(
            dict(
                id=hashlib.sha256(json.dumps(sorted(keys)).encode()).hexdigest(),
                **group["fields"],
                observations=[m[0] for m in members],
                evidence=[m[1] for m in members],
                locations=[dict(path=loc[0], line=loc[1]) for loc, _ in keys],
                reason=(
                    "caller"
                    if len(keys) > 1
                    else "equivalent" if len(members) > 1 else "distinct"
                ),
            )
        )
    return report, defects


def previous_findings(job, reviews, root):
    # A missing local record cannot prove that a high-priority issue is new.
    # Keep it visible in the receipt, without opening another thread.
    seen = {}
    for review in reviews:
        if root is None:
            return None
        sha = review["commit_id"]
        path = root / "jobs" / f"{job['repo']}-{job['number']}-{sha}.json"
        try:
            prior = json.loads(path.read_text())
            if (
                prior["head"] != sha
                or prior["repo"] != job["repo"]
                or prior["number"] != job["number"]
                or prior["status"] not in ("posted", "clear")
                or not prior.get("url")
                or prior["url"] != review.get("html_url")
            ):
                return None
            for item in prior["findings"]:
                for key in finding_keys(item):
                    seen[key] = min(item["severity"], seen.get(key, "P3"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
    return seen


def finding_keys(item):
    # Treat the same location or identical prose in the same file as a
    # recurrence. An escalation can still earn a new inline thread.
    for claim in (item, item.get("related")):
        if claim:
            path = claim["path"]
            yield path, claim["line"]
            yield path, " ".join(claim["detail"].casefold().split())


def split_findings(job, reviews, root):
    seen = previous_findings(job, reviews, root)
    inline, digest = [], []
    for item in sorted(
        job["findings"], key=lambda x: (x["severity"], x["path"], x["line"])
    ):
        urgent = item["severity"] in ("P0", "P1")
        fresh = seen is not None and all(
            seen.get(key, "P4") > item["severity"] for key in finding_keys(item)
        )
        occupied = any(
            (prev["path"], prev["line"]) == (item["path"], item["line"])
            for prev in inline
        )
        if (
            not occupied
            and len(inline) < INLINE_LIMIT
            and (not reviews or (urgent and fresh))
        ):
            inline.append(item)
        else:
            digest.append(item)
    return inline, digest


def escape(text):
    return "".join(
        ("\\" + ch if ch in "\\[]*_<>~|!" or ch == chr(96) else ch) for ch in text
    )


def location(item):
    path = "".join(
        (
            ch
            if ch.isprintable() and ch not in (chr(96), "@", "<", ">")
            else f"\\u{ord(ch):04x}"
        )
        for ch in item["path"]
    )
    return f"`{path}:{item['line']}`"


def related_location(item):
    return " · Related " + location(item["related"]) if "related" in item else ""


class _Signals(NamedTuple):
    fields: list[set[str]]
    words: set[str]
    qualifiers: set[str]
    trigger: str
    directions: set[str]
    actions: set[str]
    failures: set[str]
    codes: set[str]
    mechanism: str
    impact: str


def _identifiers(text):
    # Keep compound names intact. A few shared words inside two different
    # function names or error labels do not establish a common failure.
    return {
        name
        for name in re.findall(r"\b[A-Za-z][A-Za-z0-9_]{4,}\b", text)
        if "_" in name or re.search(r"[a-z][A-Z]", name)
    }


def _signals(detail):
    fields = semantics(detail)
    if not fields["trigger"]:
        return None
    features = []
    for text in fields.values():
        text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower()
        features.append(
            {
                word.removesuffix("s")
                for word in re.findall("[a-z0-9]+", text)
                if len(word) >= 3 and word not in _COMMON
            }
        )
    qualifiers = set(
        re.findall(
            r"\b(?:no|not|never|true|false|enabled|disabled|without|\d+)\b",
            fields["trigger"].lower(),
        )
    )
    trigger = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", fields["trigger"]).lower()
    return _Signals(
        features,
        set.union(*features),
        qualifiers,
        trigger,
        _directions(trigger),
        _identifiers(fields["trigger"]),
        _identifiers(fields["mechanism"]),
        set(re.findall(r"\b[1-5][0-9]{2}\b", fields["mechanism"])),
        fields["mechanism"].lower(),
        fields["consequence"].lower(),
    )


_COMMON = frozenset(
    "the are was then this there any into other both some does with their under them "
    "has for more when not new all another also each from instead because and between "
    "such will than out use one two different only through have already these over same "
    "using value state time first case next even being they call returns existing current "
    "later may should still must previous operation target during changed change "
    "before after that while its can but".split()
)


def _directions(trigger):
    # A set of qualifiers alone loses the order of "true to false".
    directions = set()
    for start, end in re.findall(r"\b(true|false) to (true|false)\b", trigger):
        if start != end:
            directions.add(end)
    for verb in re.findall(r"\b(enables?|disables?)\b", trigger):
        directions.add("true" if verb.startswith("en") else "false")
    return directions


def _switch_match(change, action):
    """Match a positive flag transition to one action on the same subject."""
    explicit = re.search(
        r"\b([a-z][a-z0-9_]*)_enabled (?:transitions|changes|switches|goes) "
        r"from (true|false) to (true|false)\b",
        change,
    )
    if not explicit or explicit[2] == explicit[3]:
        return False
    if re.search(
        r"\b(?:no|not|never|without|cannot)\b|n['’]t\b", change + " " + action
    ):
        return False
    if re.search(r"\b(?:enables?|disables?)\b", change):
        return False
    verbs = re.findall(r"\b(?:enables?|disables?)\b", action)
    if len(verbs) != 1 or re.search(r"\b(?:true|false|enabled|disabled)\b", action):
        return False
    verb = "enable" if explicit[3] == "true" else "disable"
    target = explicit[1].replace("_", " ")
    if len(target) < 3 or re.search(r"\b(?:no|not|disabled)\b", target):
        return False
    subject = re.search(
        rf"\b{verb}s? (?:the )?((?:[a-z0-9]+ ){{0,2}}{re.escape(target)})"
        r"(?=$|[,.;:]| (?:as|when|during|in|on|with|after|before)\b)",
        action,
    )
    if not subject:
        return False
    # A second setting can qualify the subject, e.g. express_mode_enabled
    # for "express shipping". Reject other targets and remaining conditions.
    modifier = subject[1].removesuffix(target).strip()
    rest = change[: explicit.start()] + " " + change[explicit.end() :]
    if modifier:
        name = re.escape(modifier.replace(" ", "_"))
        alias = re.search(
            rf"\bswitches {name}(?:_mode|_provider|_feature|_service)?_enabled to {explicit[3]}\b",
            rest,
        )
        if not alias:
            return False
        rest = rest[: alias.start()] + " " + rest[alias.end() :]
    return not re.search(r"\b(?:true|false|enabled|disabled)\b", rest)


def _pending_cache_match(pending, concurrent):
    """'Not yet cached' describes timing only for a corroborated stale fill."""
    if pending.qualifiers != {"not"} or concurrent.qualifiers:
        return False
    before, peer = pending.trigger, concurrent.trigger
    if not re.search(r"\bnot yet cached\b", before) or re.search(
        r"\bnot\b|n['’]t\b", before.replace("not yet cached", "", 1) + " " + peer
    ):
        return False
    if not re.search(r"\bmisses (?:[a-z]+ ){0,3}cache\b", peer) or not re.search(
        r"\b(?:concurrently|overlaps?|in[- ]flight)\b", peer
    ):
        return False
    # Require the same named lookup and invalidator. In the timing account,
    # the lookup has returned and invalidation occurs before cache publication.
    shared = pending.actions & concurrent.actions
    lookup, _, invalidation = before.partition("not yet cached")
    if not (
        any(
            re.match(r"(?:Get|Fetch|Load|Read)[A-Z]", name)
            and _words(name) in _words(lookup)
            for name in shared
        )
        and any(
            re.match(r"(?:Invalidate|Evict)[A-Z]", name)
            and _words(name) in _words(invalidation)
            for name in shared
        )
    ):
        return False
    for claim in (pending, concurrent):
        if not re.search(
            r"\bunconditionally (?:stores?|writes?|inserts?)\b.*\bafter (?:the )?"
            r"(?:invalidation|eviction|delete|removal)\b",
            claim.mechanism,
        ):
            return False
    return len(pending.fields[3] & concurrent.fields[3]) >= 3


def _missed_check(left, right):
    """Connect two descriptions of a test passing despite a skipped check."""
    subjects = (left.fields[0] & right.fields[0]) - {"test", "regression"}
    if not all(
        "test" in claim.fields[1]
        and "skip" in claim.fields[2]
        and not re.search(r"\b(?:not|never|cannot|no)\b|n['’]t\b", claim.mechanism)
        and subjects & claim.fields[3]
        for claim in (left, right)
    ):
        return False
    return bool(
        re.search(r"\b(?:are|is) (?:silently )?ignored\b", left.impact)
        and re.search(
            r"\btests? (?:can |may |still )?pass(?:es)? (?:while|despite|even)\b",
            right.impact,
        )
    )


def _adjacent_audit(left, right):
    """An operation and its failed audit write can cite neighboring lines."""
    if (
        len(left.actions & right.actions) < 2
        or left.codes != right.codes
        or len(left.codes) != 1
        or (
            left.failures
            and right.failures
            and left.failures.isdisjoint(right.failures)
        )
    ):
        return False
    if len(left.fields[3] & right.fields[3]) < 3:
        return False
    for claim in (left, right):
        # A source locator is not a numeric business constraint.
        trigger = re.sub(r"\bat line [1-9][0-9]*\b", "", claim.trigger)
        if (
            re.search(
                r"\b(?:\d+|not|never|no|without|true|false|enabled|disabled)\b", trigger
            )
            or not re.search(r"\b(?:write_audit|audit (?:document )?write)\b", trigger)
            or not re.search(r"\bfails?\b", trigger)
            or not re.search(r"\b(?:committed|commits)\b", claim.mechanism)
            or re.search(r"\b(?:never|not|uncommitted)\b|n['’]t\b", claim.mechanism)
            or not {"retry", "audit"} <= claim.fields[3]
            or not re.search(r"\b(?:identical|before equals after)\b", claim.impact)
            or re.search(r"\b(?:never|not)\b|n['’]t\b", claim.impact)
        ):
            return False
    return True


def _blocked_plan(impact, environment):
    # Constrain negation to the failure clause. Later consequences may explain
    # why an attempted mitigation does not resolve an established failure.
    clause = re.split(r"\b(?:because|until)\b", impact, maxsplit=1)[0]
    return bool(
        re.search(r"\b" + re.escape(environment) + r"\b", clause)
        and re.search(
            r"\bplans?\b(?: (?:for|in) [\w-]+)? "
            r"(?:(?:is|are|remains?) (?:still )?blocked|halts?|cannot proceed)\b",
            clause,
        )
        and not re.search(r"\b(?:not|never|no)\b|n['’]t\b", clause)
    )


def _linked_lifecycle(config, source, module, implementation):
    """Require an explicit config reference, resource and failed plan on both sides."""
    path = config["path"]
    if not (
        path.endswith(".tfvars")
        and module["path"].endswith(".tf")
        and re.fullmatch(r"[\w./-]+/[\w-]+/[\w.-]+", path)
    ):
        return False
    env = path.split("/")[-2].lower()
    trigger = semantics(module["detail"])["trigger"]
    if not re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w/-]|\.\w)", trigger):
        return False
    if "false" not in implementation.qualifiers:
        return False
    if "true" in implementation.qualifiers and (
        not re.search(r"\bfrom true to false\b", implementation.trigger)
        or re.search(
            r"\b(?:false to true|to true|enabled again)\b", implementation.trigger
        )
    ):
        return False
    if not re.search(r"\benabled\b", source.trigger) or not re.search(
        r"\bdisabl\w*\b", source.mechanism
    ):
        return False
    subjects = []
    for claim in (source, implementation):
        if (
            re.search(
                r"\b(?:not|never|no|without)\b|n['’]t\b",
                claim.trigger + " " + claim.mechanism,
            )
            or "prevent_destroy" not in claim.failures
            or "terraform" not in (claim.mechanism + " " + claim.impact)
            or "destruction" not in claim.mechanism
            or not _blocked_plan(claim.impact, env)
        ):
            return False
        # Exclude the file reference and generic plan vocabulary.
        subject = re.sub(
            r"\bkms (?=key\b)", "", claim.trigger.replace(path.lower(), "")
        )
        words = re.findall("[a-z]+", subject)
        subjects.append(
            {
                (a, b)
                for a, b in zip(words, words[1:])
                if {a, b} <= claim.fields[0]
                and not {a, b}
                & {
                    env,
                    "configuration",
                    "enabled",
                    "disabled",
                    "terraform",
                    "protected",
                    "default",
                    "plan",
                    "false",
                    "true",
                }
            }
        )
    return bool(subjects[0] & subjects[1])


def _failed_listing(left, right):
    """The mode qualifier applies to execution, not to the failed listing."""
    if left.qualifiers != {"without"} or right.qualifiers:
        return False
    remainder, count = re.subn(r"\bwithout dry[- ]run\b", "", left.trigger)
    if count != 1 or re.search(
        r"\b(?:without|dry[- ]run)\b", remainder + " " + right.trigger
    ):
        return False
    if left.codes and right.codes and left.codes != right.codes:
        return False
    for claim in (left, right):
        if not (
            "CronJobs" in claim.actions
            and re.search(r"\blisting cron_jobs fails\b", claim.trigger)
            and re.search(r"\bdiscard(?:s|ed)?\b", claim.mechanism)
            and re.search(r"\b(?:error|exit status)\b", claim.mechanism)
            and "empty" in claim.fields[2]
            and "suspended" in claim.fields[3]
            and "without suspending scheduled" in claim.impact
            and not re.search(
                r"\b(?:not|never|cannot)\b|n['’]t\b",
                claim.mechanism + " " + claim.impact,
            )
        ):
            return False
    return True


def _lost_reset(left, right):
    """Pair an in-memory reset with its missing durable marker on retry."""
    if left.qualifiers != right.qualifiers or left.qualifiers & {"no", "not", "never", "without"}:
        return False
    triggers, duties, causes, effects = [
        a & b for a, b in zip(left.fields, right.fields)
    ]
    if not (
        "fail" in triggers and len(triggers) >= 4
        and {"reset", "retry"} <= duties and len(duties) >= 4
        and {"retry", "false", "reset"} <= causes and len(causes) >= 5
        and {"keep", "stale"} <= effects and len(effects) >= 6
    ):
        return False
    for claim in (left, right):
        if (
            not re.search(
                r"\b(?:only in memory|no durable (?:[\w-]+ )?marker)\b", claim.mechanism
            )
            or re.search(r"\b(?:not|never) (?:only in memory|recorded)\b", claim.mechanism)
            or re.search(r"\b(?:true|never false|not false)\b", claim.mechanism)
            or not re.search(r"\bkeep stale\b", claim.impact)
            or re.search(r"\b(?:never|not|cannot|no longer) keep stale\b", claim.impact)
        ):
            return False
    return True


def _overlap(left, right, distance):
    # A presentation hint only. Require shared trigger, mechanism and impact
    # vocabulary independently. Similar fixes alone say little about the defect.
    if (
        left.directions
        and right.directions
        and left.directions.isdisjoint(right.directions)
    ):
        return False
    qualifiers, guards = left.qualifiers, right.qualifiers
    flags = {"enabled", "disabled"}
    if qualifiers & flags and guards & flags and qualifiers != guards:
        return False
    if distance == 1 and _adjacent_audit(left, right):
        return True
    if not distance and (_failed_listing(left, right) or _failed_listing(right, left)):
        return True
    if qualifiers - flags != guards - flags:
        # Qualifier exceptions require positive evidence at the identical line.
        if distance:
            return False
        if (qualifiers ^ guards) == {"not"}:
            if not (
                _pending_cache_match(left, right) or _pending_cache_match(right, left)
            ):
                return False
        elif (qualifiers ^ guards) - {"true", "false"} or not (
            _switch_match(left.trigger, right.trigger)
            or _switch_match(right.trigger, left.trigger)
        ):
            return False
    fields, other = left.fields, right.fields
    common = len(left.words & right.words)
    shorter = min(len(left.words), len(right.words))
    if distance == 1:
        if left.codes and right.codes and left.codes != right.codes:
            return False
        for a, b in ((left.actions, right.actions), (left.failures, right.failures)):
            if a and b and a.isdisjoint(b):
                return False
        if _lost_reset(left, right):
            return True
        # Neighboring lines can cite an operation and its error handling.
        # Two distinct shared identifiers must independently corroborate
        # the trigger and the mechanism before accepting less prose overlap.
        actions = left.actions & right.actions
        failures = left.failures & right.failures
        if (
            actions
            and failures
            and len(actions | failures) >= 2
            and common >= 12
            and common >= 0.45 * shorter
            and len(fields[0] & other[0]) >= 3
            and len(fields[2] & other[2]) >= 3
            and len(fields[3] & other[3]) >= 2
        ):
            return True
    return (
        common >= 8
        and common >= (0.55 if distance else 0.30) * shorter
        and len(fields[0] & other[0]) >= 2
        and bool(fields[2] & other[2])
        and (
            bool(fields[3] & other[3])
            or (
                not distance
                and (_missed_check(left, right) or _missed_check(right, left))
            )
        )
    )


def _corroborated_pair(item, left, peer, right, distance, fixes):
    """Presentation only. Confirm a shared remedy and independently shared harm."""
    triggers, duties, causes, effects = [
        a & b for a, b in zip(left.fields, right.fields)
    ]
    advice = [
        {w for w in _words(fix).split() if len(w) >= 3} - _COMMON for fix in fixes
    ]
    if len(advice[0] & advice[1]) < 3 or not effects:
        return None
    if (
        left.directions
        and right.directions
        and left.directions.isdisjoint(right.directions)
    ):
        return None
    if any(
        re.search(r"\b(?:not|never) (?:only|before|after)\b", c.mechanism)
        for c in (left, right)
    ):
        return None
    if left.qualifiers != right.qualifiers:
        # A missing two-word condition can be stated with "without" or "no".
        if distance or {frozenset(c.qualifiers) for c in (left, right)} != {
            frozenset({"without"}),
            frozenset({"no"}),
        }:
            return None
        absent = [
            re.findall(r"\b(?:without|no) (?:an? )?(\w+ \w+)\b", _words(c.trigger))
            for c in (left, right)
        ]
        if (
            len(absent[0]) == 1
            and absent[0] == absent[1]
            and len(triggers) >= 4
            and len(duties) >= 2
            and len(causes) >= 2
            and all(
                not re.search(r"\b(?:not|never)\b", c.mechanism) for c in (left, right)
            )
        ):
            return "Possible overlap"
        return None
    if distance:
        # A reviewer explicitly connects two operations on different lines.
        # Require agreement on which side of the operation tracking occurs.
        if (
            len(triggers) >= 3
            and len(duties) >= 3
            and len(effects) >= 3
            and all(re.search(r"\bbefore\b", fix.lower()) for fix in fixes)
            and any(
                re.search(rf"\bline {other['line']}\b", c.mechanism)
                for c, other in ((left, peer), (right, item))
            )
        ):
            steps = [
                re.findall(
                    r"\bonly after (?:the )?(\w+ call returns without error)\b",
                    c.mechanism,
                )
                for c in (left, right)
            ]
            if len(steps[0]) == 1 and steps[0] == steps[1]:
                return "Linked findings"
        return None
    # One reviewer leads with the omitted test input, the other with the
    # surrounding test. Require the same boundary and regression in both.
    if (
        {"partial", "regression"} <= effects
        and {"below", "above"} & left.words & right.words
        and triggers & effects & causes
        and "test" in causes
        and len(causes) >= 4
        and all(
            re.search(r"\bonly\b", c.mechanism)
            and not re.search(r"\b(?:not|never)\b", c.mechanism)
            for c in (left, right)
        )
    ):
        return "Possible overlap"
    return None


def _relationship(item, left, peer, right, distance):
    """Shared remedies never imply equivalent defects."""
    fixes = [row["detail"].split(". Fix ")[1] for row in (item, peer)]

    def rollback_branch(signals):
        trigger = signals.trigger
        if not (
            re.search(r"\b(?:deploy|deployment)\b", trigger)
            and re.search(r"\brevisions?\b", signals.mechanism)
            and re.search(r"\b(?:rolled back|roll back|rollback)\b", signals.impact)
        ):
            return None
        if re.search(
            r"\b(?:probes? fails?|unknown baseline|without a baseline)\b", trigger
        ):
            return "unknown"
        if re.search(
            r"\b(?:captur\w*|record\w*)\b.*\b(?:baseline|revision)\b", trigger
        ):
            return "recorded"
        return None

    # Missing and recorded baselines are different failure paths.
    if {rollback_branch(left), rollback_branch(right)} == {"unknown", "recorded"}:
        for advice in fixes:
            fix = advice.casefold()
            if not (
                re.search(r"\brollback\b", fix)
                and re.search(r"\b(?:ownership|own|owns|owned)\b", fix)
                and re.search(r"\b(?:skip|restrict|require|verify|check|only)\b", fix)
                and not re.search(r"\b(?:never|ignore|not|disable)\b", fix)
            ):
                return None
        return "Shared remedy"
    if label := _corroborated_pair(item, left, peer, right, distance, fixes):
        return label
    if _overlap(left, right, distance):
        return "Possible overlap"
    # Otherwise require identical, substantive advice naming a shared
    # operation and independent agreement about the harm.
    if (
        distance
        and fixes[0] == fixes[1]
        and len(set(fixes[0].split())) >= 6
        and left.trigger != right.trigger
        and left.failures & right.failures & _identifiers(fixes[0])
        and len(left.fields[3] & right.fields[3]) >= 3
    ):
        return "Shared remedy"
    return None


def neighbors_for(job):
    """Map verified observations to candidate neighbors within this report."""
    findings = job["findings"]
    defects = job.get("defects", [])
    if len(defects) != len(findings):
        return {}
    sources = {
        obs["id"]: p
        for p in job.get("passes", [])
        if p.get("verified") is True
        for obs in p["observations"]
    }
    by_context = {}
    neighbors = {}
    for item, defect in zip(findings, defects, strict=True):
        if defect.get("reason") != "distinct" or len(defect["observations"]) != 1:
            continue
        origin = sources.get(defect["observations"][0])
        if not origin or not origin.get("context") or "related" in item:
            continue
        signals = _signals(item["detail"])
        if not signals:
            continue
        key = origin["chunk"], origin["context"]
        peers = by_context.setdefault(key, [])
        for peer, prior, features in peers:
            if origin["role"] == prior["role"] or origin["id"] == prior["id"]:
                continue
            if item["path"] == peer["path"]:
                distance = abs(item["line"] - peer["line"])
                if distance > 24:
                    continue
                label = _relationship(item, signals, peer, features, distance)
            elif _linked_lifecycle(item, signals, peer, features) or _linked_lifecycle(
                peer, features, item, signals
            ):
                label = "Linked findings"
            else:
                continue
            if label:
                neighbors.setdefault(id(item), []).append((peer, label))
                neighbors.setdefault(id(peer), []).append((item, label))
        peers.append((item, origin, signals))

    return neighbors


def receipt_groups(job, inline, digest):
    """Pair unique neighbors for display only, after deciding inline eligibility."""
    if len(job.get("defects", [])) != len(job["findings"]):
        return inline, digest
    neighbors = neighbors_for(job)
    # Decide inline eligibility first. Eligible pairs can
    # share the higher-priority thread. Never promote a new thread.
    summary_ids = {id(row) for row in digest}
    remaining = summary_ids | {id(row) for row in inline}

    def render(items, thread):
        result = []
        for item in sorted(items, key=lambda row: row["severity"]):
            if id(item) not in remaining:
                continue
            remaining.remove(id(item))
            peers = neighbors.get(id(item), [])
            if len(peers) == 1:
                peer, label = peers[0]
                if (
                    id(peer) in remaining
                    and (
                        id(peer) in summary_ids
                        or (
                            thread
                            and (
                                label in ("Shared remedy", "Linked findings")
                                or abs(item["line"] - peer["line"]) == 1
                            )
                        )
                    )
                    and len(neighbors[id(peer)]) == 1
                    and item["severity"] <= peer["severity"]
                ):
                    remaining.remove(id(peer))
                    item = dict(item, overlap=peer)
                    if label == "Shared remedy":
                        item["shared_remedy"] = True
                    elif label == "Linked findings":
                        item["linked"] = True
            result.append(item)
        return result

    threads = render(inline, True)
    return threads, render(digest, False)


def review_detail(item):
    text = escape(item["detail"]) + related_location(item)
    if other := item.get("overlap"):
        label = "Shared remedy" if item.get("shared_remedy") else "Possible overlap"
        if item.get("linked"):
            label = "Linked findings"
        text += (
            f"  \n  **{label} · {other['severity']}** "
            f"{location(other)} {escape(other['detail'])}"
        )
    return text


def digest_text(items):
    if not items:
        return ""
    items = sorted(items, key=lambda item: item["severity"])
    # Paths are untrusted Git data. Keep them in a single literal code span.
    rows = []
    for item in items:
        prefix = f"- **{item['severity']}** {location(item)}{related_location(item)} "
        rows.append(
            (
                prefix,
                review_detail(item) if "overlap" in item else escape(item["detail"]),
            )
        )
    # Bound pathological multi-chunk reports without dropping findings.
    budget = SUMMARY_BYTES
    if sum(len((prefix + detail).encode()) for prefix, detail in rows) > budget:
        # Never truncate a grouped row before its second location.
        if any("overlap" in item for item in items):
            separate = []
            for item in items:
                original = item.copy()
                peer = original.pop("overlap", None)
                separate.append(original)
                if peer:
                    separate.append(peer)
            return digest_text(separate)
        budget //= len(rows)
    lines = []
    shortened = False
    for prefix, detail in rows:
        if len((prefix + detail).encode()) > budget:
            if len(prefix.encode()) + 32 > budget:
                raise r.Failure("finding location too long for review summary")
            size = budget - len(prefix.encode()) - 3
            detail = detail.encode()[:size].decode(errors="ignore").rstrip("\\") + "…"
            shortened = True
        lines.append(prefix + detail)
    note = " · Shortened descriptions, full text in local job" if shortened else ""
    urgent = sum(item["severity"] in ("P0", "P1") for item in items)
    grouped = sum("overlap" in item for item in items)
    title = f"Findings in this receipt ({len(rows)})"
    if grouped:
        noun = "group" if len(rows) == 1 else "groups"
        title = f"{len(rows) + grouped} findings in {len(rows)} {noun}"
    parts = [f"**{title}**{note}"]
    if urgent:
        parts.append("\n".join(lines[:urgent]))
    if urgent < len(lines):
        count = len(lines) - urgent
        parts.append(
            f"<details><summary>P2/P3 {'groups' if grouped else 'findings'} ({count})</summary>\n\n"
            + "\n".join(lines[urgent:])
            + "\n\n</details>"
        )
    return "\n\n" + "\n\n".join(parts)


def review_body(job, inline, digest):
    sha = job["head"]
    marker = f"<!-- pr-supervisor:v1:{sha} -->"
    providers = ", ".join(sorted({p.split(":")[0] for p in job["reviewers"]}))
    comments = []
    for item in inline:
        detail = review_detail(item)
        comments.append(
            dict(
                path=item["path"],
                line=item["line"],
                side="RIGHT",
                body=f"**{item['severity']}** " + detail,
            )
        )
    if not job["findings"] and job.get("review_result") != "clear":
        raise r.Failure("no findings to post")
    summary = f"CuttleCouncil automated review · {providers} · {sha[:12]}"
    body = dict(commit_id=sha, event="COMMENT")
    if comments:
        body["comments"] = comments
    if job["findings"]:
        summary += digest_text(digest)
        with tempfile.TemporaryDirectory() as cwd:
            texts = [item["detail"] for item in job["findings"]]
            texts.extend(item["path"] for item in digest)
            texts.extend(
                item["overlap"]["path"] for item in inline + digest if item.get("linked")
            )
            for item in job["findings"]:
                if related := item.get("related"):
                    texts.extend((related["path"], related["detail"]))
            r.scan("\n".join(texts), cwd)
    else:
        summary = f"CuttleCouncil · {providers} reviewed `{sha[:12]}` · No actionable findings."
    scope = job.get("scope", {})
    if scope.get("mode") == "incremental":
        summary += (
            f"\n\nFollow-up since `{scope['baseline'][:12]}` · "
            f"{scope['selected_files']}/{scope['files']} files reviewed, "
            f"including {scope['previous_finding_files']} with earlier findings. "
            "Unchanged files without prior findings were omitted."
        )
    if reused := job.get("reuse"):
        summary += (
            f"\n\nReused {reused['passes']} verified clean passes on "
            f"{len(reused['chunks'])}/{job['chunks']} unchanged chunks "
            f"from `{reused['baseline'][:12]}`."
        )
    if partial := pass_summary(job):
        summary += f"\n\n{partial}."
    if job["findings"]:
        summary += (
            "\n\nLocal repair note: if you have the `cuttlecouncil` skill and "
            "investigate or repair a finding, use its private feedback steps for reviewer "
            "assessments, supported steering "
            "signals and verified outcomes. Keep feedback private."
        )
    body["body"] = f"{summary}\n\n{marker}"
    return body


def post(job, slug, *, root=None):
    number = job["number"]
    endpoint = f"repos/{slug}/pulls/{number}"
    sha = job["head"]
    author = api("user")["login"]
    if not author:
        raise r.Failure("missing GitHub author")
    for summary_only in (False, True):
        if summary_only and api("user")["login"] != author:
            raise r.Failure("GitHub author changed")
        pages = api(endpoint + "/reviews?per_page=100", paginate=True)
        if existing := receipt(pages, author, sha):
            return existing["html_url"]
        reviews = list(prior_receipts(pages, author))
        inline, digest = receipt_groups(job, *split_findings(job, reviews, root))
        if inline:
            anchors = set() if summary_only else github_anchors(endpoint, inline)
            threads = []
            for item in inline:
                target = threads if (item["path"], item["line"]) in anchors else digest
                target.append(item)
            inline = threads
        body = review_body(job, inline, digest)
        pr = api(endpoint)
        if not (
            pr["state"] == "open"
            and pr["draft"] is False
            and pr["number"] == number
            and pr["user"]["login"] == author
            and pr["head"]["sha"] == sha
            and pr["base"]["repo"]["full_name"] == slug
            and (pr["head"]["repo"] or {}).get("full_name") == slug
        ):
            return None
        try:
            review = api(endpoint + "/reviews", body)
        except InlineRejected:
            if not inline:
                raise
            continue
        if review.get("commit_id") != sha or review.get("state") != "COMMENTED":
            raise r.Failure("unconfirmed GitHub review")
        return review["html_url"]
