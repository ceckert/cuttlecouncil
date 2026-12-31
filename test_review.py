"""Integration tests use local Git repos and fake executables. Never call a provider."""

import os
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name("supervisor.py")


class TestReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "src"
        self.repo.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = dict(
            os.environ,
            HOME=str(self.root),
            GIT_CONFIG_NOSYSTEM="1",
            PATH=f"{self.bin}:{os.environ['PATH']}",
            OPENAI_API_KEY="canary",
            ANTHROPIC_API_KEY="canary",
            GOOGLE_API_KEY="canary",
            CODEX_API_KEY="canary",
        )
        for k in list(self.env):
            if k.startswith("GIT_") and k != "GIT_CONFIG_NOSYSTEM":
                del self.env[k]
        self.git("init", "-b", "main")
        self.git("config", "user.email", "example@example.com")
        self.git("config", "user.name", "Local tester")
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.commit("change")
        self.head = self.git("rev-parse", "HEAD")
        self.git("remote", "add", "origin", "https://github.com/example/widget.git")
        self.state = self.root / ".local/share/pr-supervisor"
        (self.state / "jobs").mkdir(parents=True)
        self.fake("gh", 'cat "$HOME/pr.json"')
        self.config = dict(
            slugs={"widget": "example/widget"},
            repos={"widget": str(self.repo)},
            providers=["codex", "agy:gemini-test", "claude:opus"],
            reserve=0.10,
            notify=False,
        )
        self.fake("gitleaks", "grep -q change")
        for name in ("codex", "claude", "agy"):
            self.fake(
                name,
                """
case "$*" in
  'app-server --stdio')
     read -r line
     echo '{"id":1,"result":{}}'
     read -r line
     read -r line
     echo '{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":50}}}}'
     exit 0;;
  'usage --json')
     echo '{"status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"buckets":[{"id":"gemini-weekly","remaining_fraction":0.5},{"id":"gemini-5h","remaining_fraction":0.9}]}]}}}'
     exit 0;;
  'login status') echo 'Logged in using ChatGPT' >&2; exit 0;;
  'login --status') exit 0;;
  '--restricted auth status --json') echo '{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty","subscriptionType":"max"}'; exit 0;;
esac
test ! -e file
grep -q change
echo "$0 $*" >> "$HOME/calls"
case "$0" in
  */agy) echo '{"event":"result","result":{"status":"SUCCESS","response":"{\\\"findings\\\":[]}"}}';;
  */claude) echo '{"type":"result","subtype":"success","result":"{\\\"findings\\\":[]}"}';;
  *) echo '{"findings":[]}';;
esac
""",
            )

    def fake(self, name, body):
        file = self.bin / name
        file.write_text(
            '#!/bin/sh\nset -eu\nif env | grep -q "canary"; then exit 9; fi\n'
            + body
            + "\n"
        )
        file.chmod(0o700)

    def execute(self, *args, cwd=None, success=True, stdin=""):
        r = subprocess.run(
            args,
            cwd=cwd or self.repo,
            env=self.env,
            text=True,
            input=stdin,
            capture_output=True,
        )
        self.assertEqual(r.returncode == 0, success, r.stdout + r.stderr)
        return (r.stdout + r.stderr).strip()

    def git(self, *args, **kw):
        return self.execute("git", *args, **kw)

    def cli(self, *args, **kw):
        return self.execute(sys.executable, "-I", SCRIPT, *args, **kw)

    def commit(self, contents, name="file"):
        (self.repo / name).write_text(contents + "\n")
        self.git("add", name)
        self.git("commit", "-m", "test")

    def run_pr(self, number=1):
        (self.state / "settings.json").write_text(json.dumps(self.config))
        head = self.git("rev-parse", "HEAD")
        pr = dict(
            isDraft=False,
            isCrossRepository=False,
            number=number,
            baseRefOid=self.base,
            headRefOid=head,
            headRepository={"nameWithOwner": "example/widget"},
        )
        (self.root / "pr.json").write_text(json.dumps([pr]))
        self.cli("tick")
        return json.loads(
            (self.state / "jobs" / f"widget-{number}-{head}.json").read_text()
        )

    def large_review(self):
        self.config["incremental"] = True
        self.fake(
            "gh",
            """case "$*" in
          *check-runs*) printf 'HTTP/2.0 200 OK\\n\\n'; echo '{"check_runs":[{"conclusion":"success"}]}';;
          *) cat "$HOME/pr.json";;
        esac""",
        )
        text = "change " + "x" * 72 + "\n"
        self.commit(text * 700, "alpha.py")
        self.commit(text * 700, "beta.py")
        first = self.run_pr()
        self.assertEqual(first["status"], "clear")
        self.assertEqual(first["chunks"], 2)
        self.assertTrue(first["complete"])
        self.commit(text * 701, "beta.py")
        return first

    def test_focus_small_document_revision_of_broad_review(self):
        self.config["incremental"] = True
        self.fake(
            "gh",
            """case "$*" in
          *check-runs*) printf 'HTTP/2.0 200 OK\\n\\n'; echo '{"check_runs":[{"conclusion":"success"}]}';;
          *) cat "$HOME/pr.json";;
        esac""",
        )
        self.commit(("change " + "x" * 72 + "\n") * 700, "alpha.py")
        self.commit(("change " + "y" * 72 + "\n") * 700, "beta.py")
        self.commit("change help text", "README.md")
        first = self.run_pr()
        self.assertEqual(first["plan"]["depth"], "high")
        self.assertEqual(first["chunks"], 2)
        self.commit("change helpful text", "README.md")
        second = self.run_pr()
        self.assertEqual(second["scope"]["mode"], "incremental", second["scope"])
        self.assertEqual(second["scope"]["delta_lines"], 2)
        self.assertEqual(second["scope"]["selected_files"], 1)
        self.assertEqual(second["plan"]["seats"], first["plan"]["seats"])
        self.assertEqual((first["calls"]["reviewer"], second["calls"]["reviewer"]), (4, 2))
        signal = self.cli("feedback", "signal", "widget", "1", second["head"], "tests")
        self.assertFalse(json.loads(signal)["grade"])
        trends = json.loads(self.cli("feedback", "trends"))
        if trends["protected"]:
            self.assertEqual(trends["total"], {})
        else:
            self.assertEqual(trends["total"]["agent_tests"], 1)
            self.assertEqual(trends["total"]["small_docs"], 1)
        self.commit("change more helpful text", "README.md")
        self.assertEqual(self.run_pr()["scope"]["mode"], "full")

    def test_broad_docs_followup_keeps_verified_minor_finding_files(self):
        self.config["providers"] = ["codex", "claude:opus"]
        self.config["incremental"] = True
        self.fake(
            "gh",
            """case "$*" in
          *check-runs*) printf 'HTTP/2.0 200 OK\\n\\n'; echo '{"check_runs":[{"conclusion":"success"}]}';;
          *) cat "$HOME/pr.json";;
        esac""",
        )
        script = self.bin / "codex"
        script.write_text(script.read_text().replace(
            "grep -q change",
            """if grep -q 'change old instructions'; then
              echo '{"findings":[{"path":"notes.md","line":1,"evidence":"change old instructions","detail":"The sample references the previous argument.","severity":"P2"}]}'
              exit 0
            fi""",
        ))
        for name in ("alpha.py", "beta.py"):
            self.commit(("change " + "x" * 72 + "\n") * 700, name)
        self.commit("change old instructions", "notes.md")
        self.commit("change help", "README.md")
        first = self.run_pr()
        self.assertEqual(first["status"], "findings", first)
        self.assertEqual(first["chunks"], 2)
        self.commit("change help again", "README.md")
        later = self.run_pr()
        self.assertEqual(later["scope"]["mode"], "incremental", later["scope"])
        self.assertEqual(later["scope"]["selected_files"], 2)
        self.assertEqual(later["scope"]["previous_finding_files"], 1)
        self.assertEqual(later["plan"]["seats"], first["plan"]["seats"])
        self.assertEqual((first["calls"]["reviewer"], later["calls"]["reviewer"]), (4, 2))

    def test_repeat_refreshes_both_pending_heads_without_another_model_plan(self):
        self.config["incremental"] = True
        self.fake(
            "gh",
            """case "$*" in
          *check-runs*) printf 'HTTP/2.0 200 OK\\n\\n'; echo '{"check_runs":[{"conclusion":null}]}';;
          *graphql*) cat "$HOME/resolved.json";;
          *) cat "$HOME/pr.json";;
        esac""",
        )
        self.commit("change prior", "prior.py")
        self.commit("change unrelated", "unrelated.py")
        first = self.run_pr()
        self.commit("change revised")
        current = self.git("rev-parse", "HEAD")

        def commit(oid):
            return dict(
                oid=oid,
                statusCheckRollup=dict(
                    contexts=dict(
                        pageInfo=dict(hasNextPage=False),
                        nodes=[
                            dict(
                                __typename="CheckRun",
                                name="tests",
                                status="COMPLETED",
                                conclusion="SUCCESS",
                            )
                        ],
                    )
                ),
            )

        data = dict(
            repository=dict(
                nameWithOwner="example/widget",
                old=commit(first["head"]),
                new=commit(current),
            )
        )
        (self.root / "resolved.json").write_text(json.dumps(dict(data=data)))
        second = self.run_pr()
        self.assertEqual(second["scope"]["mode"], "incremental", second["scope"])
        self.assertEqual(second["scope"]["selected_files"], 1)
        self.assertEqual(second["plan"]["ci"]["pending"], 1)
        self.assertEqual(second["ci_refresh"]["result"], "passed")
        self.assertEqual(second["ci_refresh"]["attempts"], 1)
        self.assertEqual(second["calls"]["jev"], 0)
        self.assertEqual(
            first,
            json.loads(
                (self.state / "jobs" / f"widget-1-{first['head']}.json").read_text()
            ),
        )

    def test_verified_reuse_of_clean_chunk(self):
        first = self.large_review()
        later = self.run_pr()
        self.assertEqual(later["status"], "clear")
        self.assertTrue(later["complete"])
        self.assertEqual(later["scope"]["mode"], "full")
        self.assertEqual(later["reuse"]["chunks"], [1])
        self.assertEqual(later["reuse"]["baseline"], first["head"])
        fresh = [p for p in later["passes"] if not p["cached"]]
        hits = [p for p in later["passes"] if p["cached"]]
        self.assertEqual(
            hits, [dict(p, cached=True) for p in first["passes"] if p["chunk"] == 1]
        )
        self.assertEqual(len(hits), 2)
        self.assertEqual([p["chunk"] for p in fresh], [2, 2])
        self.assertEqual(len((self.root / "calls").read_text().splitlines()), 6)

    def test_reuse_across_unstarted_superseded_push(self):
        first = self.large_review()
        abandoned = dict(
            kind="review",
            repo="widget",
            number=1,
            head="e" * 40,
            base=self.base,
            status="superseded",
            updated=first["updated"] + 1,
            seconds=dict(queue=5),
        )
        path = self.state / "jobs" / ("widget-1-" + abandoned["head"] + ".json")
        path.write_text(json.dumps(abandoned))
        later = self.run_pr()
        self.assertEqual(later["reuse"]["baseline"], first["head"])
        self.assertEqual(later["reuse"]["chunks"], [1])

    def test_only_fresh_panel_from_previous_revision_is_reusable(self):
        first = self.large_review()
        # Fast runners can finish both fixtures in the same second. History
        # deliberately refuses to guess which of two tied jobs is newer.
        first["updated"] -= 10
        path = self.state / "jobs" / f"widget-1-{first['head']}.json"
        path.write_text(json.dumps(first))
        second = self.run_pr()
        self.assertEqual(second["reuse"]["chunks"], [1])
        self.commit(("change " + "x" * 72 + "\n") * 701, "alpha.py")
        third = self.run_pr()
        self.assertEqual(third["reuse"]["baseline"], second["head"])
        self.assertEqual(third["reuse"]["chunks"], [2])
        self.assertEqual(
            [p["cached"] for p in third["passes"]], [False] * 2 + [True] * 2
        )

    def test_corrupt_proof_rechecks_entire_panel(self):
        first = self.large_review()
        digest = first["passes"][1]["digest"]
        path = self.state / (digest + ".review.json")
        answer = json.loads(path.read_text())
        answer["attempt_id"] = "c" * 64
        path.write_text(json.dumps(answer))
        later = self.run_pr()
        self.assertEqual(later["status"], "clear")
        self.assertNotIn("reuse", later)
        self.assertFalse(any(p["cached"] for p in later["passes"]))
        self.assertEqual(len((self.root / "calls").read_text().splitlines()), 8)

    def test_unchanged_panel_is_scanned_even_when_eligible(self):
        self.large_review()
        calls = (self.root / "calls").read_bytes()
        self.fake("gitleaks", "if grep -q alpha.py; then exit 42; fi")
        later = self.run_pr()
        self.assertEqual(later["status"], "security_hold")
        self.assertNotIn("reuse", later)
        self.assertEqual((self.root / "calls").read_bytes(), calls)

    def test_partial_baseline_never_authorizes_reuse(self):
        first = self.large_review()
        first["complete"] = False
        path = self.state / "jobs" / f"widget-1-{first['head']}.json"
        path.write_text(json.dumps(first))
        later = self.run_pr()
        self.assertNotIn("reuse", later)
        self.assertEqual(len((self.root / "calls").read_text().splitlines()), 8)

    def followup_fixture(self):
        self.fake(
            "gh",
            """case "$*" in
          *check-runs*) printf 'HTTP/2.0 200 OK\\n\\n'; echo '{"check_runs":[{"conclusion":"success"}]}';;
          *) cat "$HOME/pr.json";;
        esac""",
        )
        self.commit("change prior context", "prior.py")
        self.commit("change unnecessary file", "unrelated.py")
        first = self.run_pr()
        self.assertEqual(first["scope"]["mode"], "full")
        self.assertTrue(first["complete"])
        path = self.state / "jobs" / f"widget-1-{first['head']}.json"
        self.commit("change revised")
        return path, first

    def test_scoped_followup_revisits_previous_findings(self):
        path, first = self.followup_fixture()
        first.update(
            status="findings",
            review_result="findings",
            findings=[
                dict(
                    path="prior.py",
                    line=1,
                    severity="P2",
                    detail="Private earlier reasoning.",
                )
            ],
        )
        path.write_text(json.dumps(first))
        self.config["incremental"] = True
        for provider in ("codex", "claude", "agy"):
            script = self.bin / provider
            script.write_text(
                script.read_text().replace("grep -q change", 'cat > "$HOME/prompt"')
            )
        later = self.run_pr()
        self.assertEqual(later["status"], "clear")
        scope = later["scope"]
        self.assertEqual(scope["mode"], "incremental")
        self.assertEqual(scope["selected_files"], 2)
        self.assertEqual(scope["previous_finding_files"], 1)
        self.assertLess(scope["selected_bytes"], scope["full_bytes"])
        self.assertEqual(scope["baseline"], first["head"])
        prompt = (self.root / "prompt").read_text()
        self.assertIn("+1:change revised", prompt)
        self.assertIn("prior context", prompt)
        self.assertNotIn("unnecessary file", prompt)
        self.assertNotIn("Private earlier reasoning", prompt)
        self.assertEqual(later["plan"]["files"], 3)
        self.commit("change again")
        self.assertEqual(self.run_pr()["scope"]["mode"], "full")

    def test_scope_preview_without_enabling_or_dispatching(self):
        path, first = self.followup_fixture()
        pr = json.loads((self.root / "pr.json").read_text())
        pr[0]["headRefOid"] = self.git("rev-parse", "HEAD")
        (self.root / "pr.json").write_text(json.dumps(pr))
        calls = (self.root / "calls").read_text()
        preview = json.loads(self.cli("plan", "widget", "1"))["follow_up_preview"]
        self.assertFalse(preview["enabled"])
        self.assertEqual(preview["mode"], "incremental")
        self.assertEqual(preview["selected_files"], 1)
        self.assertEqual(preview["selected_paths"], ["file"])
        self.assertEqual((self.root / "calls").read_text(), calls)
        self.assertEqual(self.run_pr()["scope"]["mode"], "full")

    def test_full_patch_still_scanned_before_incremental_call(self):
        self.followup_fixture()
        self.config["incremental"] = True
        self.fake("gitleaks", "! grep -q unnecessary")
        calls = (self.root / "calls").read_text()
        self.assertEqual(self.run_pr()["status"], "security_hold")
        self.assertEqual((self.root / "calls").read_text(), calls)

    def test_non_ancestor_gets_full_review(self):
        self.followup_fixture()
        self.config["incremental"] = True
        self.git("switch", "-c", "replacement", self.base)
        self.commit("change replacement")
        self.commit("change second file", "prior.py")
        self.assertEqual(self.run_pr()["scope"]["mode"], "full")

    def test_incomplete_baseline_cannot_narrow_review(self):
        path, first = self.followup_fixture()
        first["skipped"] = [dict(role="regression")]
        path.write_text(json.dumps(first))
        self.config["incremental"] = True
        self.assertEqual(self.run_pr()["scope"]["mode"], "full")

    def test_selection_cache_and_clean_environment(self):
        (self.repo / "file").write_text("dirty")
        self.assertEqual(self.run_pr()["status"], "clear")
        self.assertEqual(self.run_pr(2)["status"], "clear")
        self.assertEqual(len((self.root / "calls").read_text().splitlines()), 1)
        for n in range(3, 5):
            self.commit("change " + str(n))
            self.assertEqual(self.run_pr(n)["status"], "clear")
        calls = (self.root / "calls").read_text()
        self.assertEqual(len(calls.splitlines()), 3)
        for arg in (
            "--ignore-user-config",
            "--restricted",
            "--model opus",
            '"useG1Credits":false',
        ):
            self.assertIn(arg, calls)

    def test_fresh_install_update_preview_and_dashboard(self):
        self.cli("setup", str(self.repo))
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            self.assertEqual(
                (self.state / name).read_bytes(), SCRIPT.with_name(name).read_bytes()
            )
        launcher = self.root / ".local/bin/cuttlecouncil"

        def installed(*args):
            return self.execute(launcher, *args)

        self.assertIn("GitHub findings False", installed("status"))
        self.assertFalse((self.root / "Library/LaunchAgents").exists())
        settings = (self.state / "settings.json").read_bytes()
        installed("drain", "on")
        self.assertIn("drain True", installed("status"))
        installed("drain", "off")
        self.assertIn("drain False", installed("status"))
        self.assertEqual(settings, (self.state / "settings.json").read_bytes())
        installed("providers", "claude", "agy")
        installed("incremental", "on")
        self.assertIn("incremental True", installed("status"))
        installed("incremental", "off")
        self.assertIn("incremental False", installed("status"))
        installed("ci-wait", "on")
        self.assertIn("wait for CI True", installed("status"))
        installed("ci-wait", "off")
        self.assertIn("wait for CI False", installed("status"))
        installed("posting", "on")
        self.cli("setup")
        self.assertIn("claude:opus", installed("status"))
        self.assertIn("GitHub findings True", installed("status"))
        installed("posting", "off")
        self.assertEqual(json.loads(installed("waybar"))["class"], "no-poll")
        pr = dict(
            isDraft=False,
            isCrossRepository=False,
            number=4,
            baseRefOid=self.base,
            headRefOid=self.head,
            headRepository={"nameWithOwner": "example/widget"},
        )
        (self.root / "pr.json").write_text(json.dumps([pr]))
        self.assertEqual(
            json.loads(installed("plan", "widget", "4"))["depth"], "medium"
        )
        self.assertFalse((self.root / "calls").exists())
        installed("seed")
        installed("tick")
        self.assertFalse((self.root / "calls").exists())

    def test_result_cli(self):
        self.run_pr()
        self.fake("gh", """printf 'HTTP/2.0 200 OK\\n\\n'; cat "$HOME/pr.json" """)
        pr = dict(
            number=1,
            head=dict(sha=self.head),
            base=dict(repo=dict(full_name="example/widget")),
            state="open",
            draft=False,
        )
        (self.root / "pr.json").write_text(json.dumps(pr))
        self.assertEqual(
            json.loads(self.cli("result", "widget", "1"))["status"], "clear"
        )

    def test_codex_reserve_boundary(self):
        self.config.update(providers=["codex"], reserve=0.03)
        (self.state / "settings.json").write_text(json.dumps(self.config))
        fake = (self.bin / "codex").read_text()
        for used, reason in (
            (96, "ready"),
            (97, "reserve reached"),
            (98, "reserve reached"),
            (100, "quota exhausted"),
        ):
            with self.subTest(used=used):
                (self.bin / "codex").write_text(
                    fake.replace('"usedPercent":50', f'"usedPercent":{used}')
                )
                self.assertEqual(self.cli("quota").split(maxsplit=2)[2], reason)

    def test_unknown_quota_and_bad_login_wait(self):
        self.fake("codex", "echo 'Logged in with API key'")
        self.fake("agy", "exit 1")
        self.config["providers"] = ["codex", "agy:gemini-test"]
        result = self.run_pr()
        self.assertEqual(result["status"], "waiting")
        self.assertFalse((self.root / "calls").exists())

    def test_large_review_reaches_the_final_fragment(self):
        self.commit(("change " + "x" * 90 + "\n") * 4200, "wide.py")
        job = self.run_pr()
        self.assertEqual(job["status"], "clear")
        self.assertGreater(job["chunks"], 4)
        self.assertTrue(job["complete"])
        self.assertEqual(
            {entry["chunk"] for entry in job["passes"]},
            set(range(1, job["chunks"] + 1)),
        )
        self.assertEqual(len(job["passes"]), job["chunks"] * len(job["plan"]["seats"]))

    def test_automatic_sizing_reviews_large_patch_once_without_operator_retry(self):
        self.commit(("change " + "x" * 82_000 + "\n") * 30, "wide.py")
        job = self.run_pr()
        self.assertEqual(job["status"], "clear")
        self.assertTrue(job["complete"])
        self.assertEqual(job["chunks"], 30)
        self.assertNotIn("operator_retry", job)
        self.assertNotIn("large_review", job)
        self.assertEqual(
            job["calls"]["reviewer"], job["chunks"] * len(job["plan"]["seats"])
        )
        calls = (self.root / "calls").read_text()
        self.assertIn('"useG1Credits":false', calls)
        self.assertNotIn('"useG1Credits":true', calls)
        self.assertEqual(self.run_pr()["calls"], job["calls"])
        self.assertEqual((self.root / "calls").read_text(), calls)

    def test_automatic_sizing_keeps_full_scan_and_credential_holds(self):
        self.commit(("change " + "x" * 90 + "\n") * 12000, "wide.py")
        self.fake("gitleaks", "if grep -q '^diff --git'; then exit 1; fi")
        self.assertEqual(self.run_pr()["status"], "security_hold")
        self.fake("gitleaks", "cat >/dev/null")
        self.commit("change", ".env.local")
        held = self.run_pr()
        self.assertEqual(held["status"], "security_hold")
        self.assertEqual(held["security"]["path"], ".env.local")
        self.assertFalse((self.root / "calls").exists())

    def test_automatic_sizing_rejects_too_many_chunks_below_byte_cap(self):
        self.commit(("change " + "x" * 51_000 + "\n") * 37, "wide.py")
        job = self.run_pr()
        self.assertEqual(job["status"], "incomplete")
        self.assertIn("36 chunks", job["error"])
        self.assertEqual(job["calls"]["reviewer"], 0)
        self.assertFalse((self.root / "calls").exists())

    def test_automatic_sizing_hard_limit_stops_before_reviewer(self):
        self.commit(("change " + "x" * 100 + "\n") * 28000, "wide.py")
        job = self.run_pr()
        self.assertEqual(job["status"], "incomplete")
        self.assertIn("3,000,000", job["error"])
        self.assertEqual(job["calls"]["reviewer"], 0)
        self.assertEqual(self.run_pr()["updated"], job["updated"])
        self.assertFalse((self.root / "calls").exists())

    def test_credential_filters(self):
        self.fake("gitleaks", "exit 1")
        self.assertIn("gitleaks", self.run_pr()["error"])
        self.commit("change", ".env.local")
        self.assertIn("withheld", self.run_pr()["error"])
        self.assertFalse((self.root / "calls").exists())

    def test_sensitive_source_auto_reviews_each_clean_head_after_scans(self):
        self.fake("gitleaks", 'cat >>"$HOME/scanned"\necho >>"$HOME/scanned"')
        self.commit("change old", "handleSecrets.ts")
        self.base = self.git("rev-parse", "HEAD")
        for text in ("change new", "change again"):
            (self.root / "scanned").write_text("")
            self.commit(text, "handleSecrets.ts")
            job = self.run_pr()
            self.assertEqual(job["status"], "clear")
            self.assertNotIn("source_approval", job)
            scans = (self.root / "scanned").read_text().splitlines()
            self.assertIn("change old", scans)
            self.assertIn(text, scans)
            self.assertTrue(any(line.startswith("diff --git") for line in scans))
            self.assertTrue((self.root / "calls").exists())

    def test_sensitive_shell_script_requires_all_scans_without_execution(self):
        name = "rotate-secrets.sh"
        self.commit("echo change-old", name)
        self.base = self.git("rev-parse", "HEAD")
        self.commit('echo change-new; touch "$HOME/executed"', name)
        self.fake("gitleaks", 'cat >>"$HOME/scanned"\necho >>"$HOME/scanned"')
        self.assertEqual(self.run_pr()["status"], "clear")
        scans = (self.root / "scanned").read_text()
        self.assertIn("\necho change-new", scans)
        self.assertIn("echo change-old", scans.splitlines())
        self.assertIn("diff --git", scans)
        self.assertIn("+1:echo change-new", scans)
        self.assertFalse((self.root / "executed").exists())

    def test_sensitive_markdown_requires_whole_versions_patch_and_prompt(self):
        name = "docs/guide/secrets-reference.md"
        (self.repo / "docs/guide").mkdir(parents=True)
        self.commit("change-old", name)
        self.base = self.git("rev-parse", "HEAD")
        self.commit("change-new", name)
        for number, marker in enumerate(("^change-old$", "^change-new$", "^diff --git", "^[+]1:"), 1):
            self.fake("gitleaks", f"if grep -q '{marker}'; then exit 1; fi")
            held = self.run_pr(number)
            self.assertEqual(held["status"], "security_hold")
            self.assertEqual(held["error"], "gitleaks scan failed")
            self.assertFalse((self.root / "calls").exists())
        self.fake("gitleaks", "cat >/dev/null")
        self.assertEqual(self.run_pr(5)["status"], "clear")

    def test_sensitive_shell_script_scan_failure_stops_before_provider(self):
        name = "credentials.sh"
        self.commit("echo change-old", name)
        self.base = self.git("rev-parse", "HEAD")
        self.commit("echo change-new", name)
        markers = ("^echo change-old$", "^echo change-new$", "^diff --git", "^[+]1:")
        for number, marker in enumerate(markers, 1):
            with self.subTest(marker=marker):
                self.fake("gitleaks", f"if grep -q '{marker}'; then exit 1; fi")
                job = self.run_pr(number)
                self.assertEqual(job["status"], "security_hold")
                self.assertEqual(job["error"], "gitleaks scan failed")
                self.assertFalse((self.root / "calls").exists())

    def test_upgrade_requeues_legacy_filename_hold_through_full_scans(self):
        self.commit("change", "credentials.go")
        head = self.git("rev-parse", "HEAD")
        path = self.state / "jobs" / f"widget-1-{head}.json"
        old = dict(
            kind="review",
            repo="widget",
            number=1,
            head=head,
            base=self.base,
            merge_base=self.base,
            status="inspection_required",
            updated=1,
            security=dict(paths=["credentials.go"]),
            error="source filename requires local inspection",
        )
        path.write_text(json.dumps(old))
        job = self.run_pr()
        self.assertEqual(job["status"], "clear")
        self.assertNotIn("security", job)
        self.assertNotIn("source_approval", job)
        path.write_text(json.dumps(old))
        self.fake("gitleaks", "exit 1")
        self.assertEqual(self.run_pr()["status"], "security_hold")
        self.fake("gitleaks", "cat >/dev/null")
        self.assertEqual(self.run_pr()["status"], "security_hold")

    def test_block_sensitive_source_before_review_on_full_file_hit(self):
        self.commit("change", "credentials.go")
        ident = "widget-1-" + self.git("rev-parse", "HEAD")
        self.fake(
            "gitleaks",
            """cat >/dev/null
echo '[{"RuleID":"test-rule","StartLine":1,"Secret":"never-log"}]'
exit 42""",
        )
        held = self.run_pr()
        self.assertEqual(held["status"], "security_hold")
        self.assertEqual(held["security"]["path"], "credentials.go")
        self.assertEqual(held["security"]["rule"], "test-rule")
        self.assertNotIn("never-log", json.dumps(held))
        self.cli("approve-source", ident, success=False)
        self.assertFalse((self.root / "calls").exists())

    def test_sensitive_source_base_and_patch_failures_stop_review(self):
        self.commit("change before", "secret_store.go")
        self.base = self.git("rev-parse", "HEAD")
        for number, marker in enumerate(("^change before$", "^diff --git"), 1):
            self.commit(f"change after {number}", "secret_store.go")
            self.fake("gitleaks", f"if grep -q '{marker}'; then exit 1; fi")
            self.assertEqual(self.run_pr(number)["status"], "security_hold")
            self.assertFalse((self.root / "calls").exists())

    def test_hard_block_wins_over_inspectable_source(self):
        self.commit("change", "credentials.ts")
        self.commit("change", "private.key")
        job = self.run_pr()
        self.assertEqual(job["status"], "security_hold")
        self.assertEqual(job["security"]["path"], "private.key")
        self.cli("approve-source", f"widget-1-{job['head']}", success=False)
        self.assertFalse((self.root / "calls").exists())

    def test_declaration_files_require_full_scan_not_hard_hold(self):
        import review as r

        for name in ("setup-secrets.d.mts", "setup-secrets.d.cts"):
            self.assertEqual(r.source_paths([name]), [name])
        with self.assertRaises(r.SecurityHold):
            r.source_paths(["secrets.json"])
        with self.assertRaises(r.SecurityHold):
            r.source_paths(["credentials.yaml"])
        for name in (".env.secrets.sh", "secrets.sh.key", "credentials.sh.bak"):
            with self.assertRaises(r.SecurityHold):
                r.source_paths([name])

    def test_submodule_pointer_no_checkout(self):
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},platform")
        self.git("commit", "-m", "pin")
        self.assertEqual(self.run_pr()["status"], "clear")
        self.assertFalse((self.repo / "platform").exists())


if __name__ == "__main__":
    unittest.main()
