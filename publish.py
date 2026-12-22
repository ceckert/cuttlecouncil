"""Publish one advisory GitHub review pinned to an exact PR revision."""

import json
import re
import tempfile

import review as r


def api(path, body=None, paginate=False):
    args = ["gh", "api", "--hostname", "github.com", path]
    if paginate:
        args += ["--paginate", "--slurp"]
    if body:
        args += ["--method", "POST", "--input", "-"]
    raw, _ = r.run(
        args,
        env=r.environment(),
        data=json.dumps(body).encode() if body else b"",
        timeout=45,
    )
    return json.loads(raw)


class InvalidLocation(r.Failure):
    """The answer refers to a line outside this review's patch."""


class UnverifiedEvidence(r.Failure):
    """Do not replace an unverifiable finding with a later clean answer."""


def verify_evidence(findings, lines):
    """Check all quotes before deduplication. Never persist a quote."""
    for item in findings:
        if not isinstance(item, dict):
            raise UnverifiedEvidence("missing finding evidence")
        path, line = item.get("path"), item.get("line")
        excerpt = item.get("evidence")
        if (
            not isinstance(path, str)
            or type(line) is not int
            or not isinstance(excerpt, str)
        ):
            raise UnverifiedEvidence("missing finding evidence")
        text = lines.get((path, line), "").strip()
        quote = excerpt.strip()
        if (
            not quote
            or len(quote) > 120
            or len(quote) < min(8, len(text))
            or quote not in text
        ):
            raise UnverifiedEvidence(
                "finding evidence does not match the reviewed line"
            )


def validate(findings, anchors):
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
        if (path, line) not in seen:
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


def post(job, slug):
    number = job["number"]
    endpoint = f"repos/{slug}/pulls/{number}"
    sha = job["head"]
    marker = f"<!-- pr-supervisor:v1:{sha} -->"
    author = api("user")["login"]
    pages = api(endpoint + "/reviews?per_page=100", paginate=True)
    for page in pages:
        for review in page:
            if (
                review.get("user", {}).get("login") == author
                and review["commit_id"] == sha
                and marker in (review.get("body") or "")
                and review.get("state") == "COMMENTED"
            ):
                return review["html_url"]
    providers = ", ".join(sorted({p.split(":")[0] for p in job["reviewers"]}))
    comments = []
    for item in job["findings"]:
        # Escape Markdown and keep the severity label outside generated text.
        detail = "".join(
            ("\\" + ch if ch in "\\[]*_<>~|!" or ch == chr(96) else ch)
            for ch in item["detail"]
        )
        comments.append(
            dict(
                path=item["path"],
                line=item["line"],
                side="RIGHT",
                body=f"**{item['severity']}** " + detail,
            )
        )
    if not comments and job.get("review_result") != "clear":
        raise r.Failure("no findings to post")
    summary = f"CuttleCouncil automated review · {providers} · {sha[:12]}"
    body = dict(commit_id=sha, event="COMMENT")
    if comments:
        body["comments"] = comments
        with tempfile.TemporaryDirectory() as cwd:
            r.scan("\n".join(c["detail"] for c in job["findings"]), cwd)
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
    if partial := pass_summary(job):
        summary += f"\n\n{partial}."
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
