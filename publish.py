"""Publish one advisory GitHub review pinned to an exact PR revision."""

import json
import re
import tempfile

import review as r


def api(path, body=None, paginate=False, *, timeout=45):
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
            raise UnverifiedEvidence("retry did not confirm all cited lines")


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
        raise UnverifiedEvidence(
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
    names = {"regression": "regression", "resilience": "resilience"}
    roles = sorted({names.get(item.get("role"), "extra") for item in skipped})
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
    path = item["path"]
    return (path, item["line"]), (path, " ".join(item["detail"].casefold().split()))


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
        if len(inline) < INLINE_LIMIT and (not reviews or (urgent and fresh)):
            inline.append(item)
        else:
            digest.append(item)
    return inline, digest


def escape(text):
    return "".join(
        ("\\" + ch if ch in "\\[]*_<>~|!" or ch == chr(96) else ch) for ch in text
    )


def digest_text(items):
    if not items:
        return ""
    items = sorted(items, key=lambda item: item["severity"])
    # Paths are untrusted Git data. Keep them in a single literal code span.
    rows = []
    for item in items:
        path = "".join(
            (
                ch
                if ch.isprintable() and ch not in (chr(96), "@", "<", ">")
                else f"\\u{ord(ch):04x}"
            )
            for ch in item["path"]
        )
        prefix = f"- **{item['severity']}** `{path}:{item['line']}` "
        rows.append((prefix, escape(item["detail"])))
    # Bound pathological multi-chunk reports without dropping findings.
    budget = SUMMARY_BYTES
    if sum(len((prefix + detail).encode()) for prefix, detail in rows) > budget:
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
    parts = [f"**Findings in this receipt ({len(rows)})**{note}"]
    if urgent:
        parts.append("\n".join(lines[:urgent]))
    if urgent < len(lines):
        count = len(lines) - urgent
        parts.append(
            f"<details><summary>P2/P3 findings ({count})</summary>\n\n"
            + "\n".join(lines[urgent:])
            + "\n\n</details>"
        )
    return "\n\n" + "\n\n".join(parts)


def post(job, slug, *, root=None):
    number = job["number"]
    endpoint = f"repos/{slug}/pulls/{number}"
    sha = job["head"]
    marker = f"<!-- pr-supervisor:v1:{sha} -->"
    author = api("user")["login"]
    pages = api(endpoint + "/reviews?per_page=100", paginate=True)
    if existing := receipt(pages, author, sha):
        return existing["html_url"]
    providers = ", ".join(sorted({p.split(":")[0] for p in job["reviewers"]}))
    reviews = list(prior_receipts(pages, author))
    inline, digest = split_findings(job, reviews, root)
    comments = []
    for item in inline:
        detail = escape(item["detail"])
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
            "reproduce/fix any finding above, record the verified outcome locally."
        )
    body["body"] = f"{summary}\n\n{marker}"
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
    review = api(endpoint + "/reviews", body)
    if review.get("commit_id") != sha or review.get("state") != "COMMENTED":
        raise r.Failure("unconfirmed GitHub review")
    return review["html_url"]
