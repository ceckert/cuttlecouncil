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


def validate(findings, anchors):
    seen = set()
    trusted = []
    for item in findings:
        path, line = item["path"], item["line"]
        severity = item["severity"]
        detail = item["detail"]
        if (
            type(line) is not int
            or (path, line) not in anchors
            or severity not in ("P0", "P1", "P2", "P3")
            or not isinstance(detail, str)
            or not 20 <= len(detail.strip()) <= 1400
            or re.search(
                r"(?i)https?://|www\.|@|<\s*(?:img|script|!--)|\]\s*\(", detail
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
    body = dict(
        commit_id=sha,
        event="COMMENT",
        comments=comments,
        body=f"CuttleCouncil automated review · {providers} · {sha[:12]}\n\n{marker}",
    )
    if comments:
        with tempfile.TemporaryDirectory() as cwd:
            r.scan("\n".join(c["detail"] for c in job["findings"]), cwd)
    else:
        del body["comments"]
        partial = (
            " Some additional passes were unavailable." if job.get("skipped") else ""
        )
        body["body"] = (
            f"CuttleCouncil · {providers} reviewed `{sha[:12]}` · No actionable findings.{partial}\n\n{marker}"
        )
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
