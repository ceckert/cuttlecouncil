"""Regression tests for Antigravity CLI protocol, quota parsing and validation."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish
import review as r
import routing
import supervisor as s


class AgyProtocol(unittest.TestCase):
    def test_invocation_flags_schema_and_ndjson_input(self):
        captured = {}

        def fake_run(args, *, cwd=None, env=None, data=b"", timeout=120, check=True):
            captured.update(args=args, data=data, timeout=timeout, check=check)
            events = [
                {"event": "init", "init": {"model": "gemini-helium-medium"}},
                {
                    "event": "result",
                    "result": {
                        "status": "SUCCESS",
                        "structured_output": {"findings": []},
                    },
                },
            ]
            return ("\n".join(json.dumps(e) for e in events) + "\n").encode(), b""

        metadata = {}
        with patch.object(r, "run", side_effect=fake_run):
            findings = r.invoke(
                "agy",
                "gemini-helium-medium",
                "review this patch",
                ".",
                lambda _: None,
                metadata,
                "high",
            )
        self.assertEqual(findings, [])
        self.assertEqual(metadata["model"], "gemini-helium-medium")
        self.assertEqual(metadata["requested_effort"], "model preset")
        self.assertFalse(captured["check"])
        self.assertEqual(captured["timeout"], r.AGY_PRINT_TIMEOUT + 30)
        args = captured["args"]
        for flag in (
            "--no-server",
            "--sandbox",
            "--disable-slash-commands",
            "--print-timeout",
            f"{r.AGY_PRINT_TIMEOUT}s",
            "--json-schema",
            "--model",
            "gemini-helium-medium",
        ):
            self.assertIn(flag, args)
        schema = json.loads(args[args.index("--json-schema") + 1])
        self.assertEqual(schema["type"], "object")
        self.assertIn("findings", schema["required"])
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertEqual(settings, {"toolPermission": "strict", "useG1Credits": False})
        self.assertEqual(
            json.loads(captured["data"].decode()),
            {"event": "user", "message": {"content": "review this patch"}},
        )
        self.assertTrue(captured["data"].endswith(b"\n"))

    def test_trailing_events_blank_lines_and_structured_output(self):
        finding = {
            "path": "src/app.py",
            "line": 10,
            "severity": "P2",
            "detail": "Missing bounds check allows an index error on empty input.",
        }
        stream = (
            json.dumps({"event": "init", "init": {"model": "gemini-helium-medium"}})
            + "\n\n"
            + json.dumps({"event": "step_update", "step_update": {"text_delta": "{"}})
            + "\n"
            + json.dumps(
                {
                    "event": "result",
                    "result": {
                        "status": "SUCCESS",
                        "response": "ignored when structured_output is present",
                        "structured_output": {"findings": [finding]},
                    },
                }
            )
            + "\n"
            + json.dumps({"event": "step_update", "step_update": {"done": True}})
            + "\n\n"
        )
        metadata = {}
        with patch.object(r, "run", return_value=(stream.encode(), b"")):
            got = r.invoke(
                "agy", "gemini-helium-medium", "patch", ".", lambda _: None, metadata
            )
        self.assertEqual(got, [finding])
        self.assertEqual(metadata["model"], "gemini-helium-medium")

    def test_print_timeout_finished_reason_raises_command_timeout(self):
        stream = json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": '{"findings":[]}',
                    "finished_reason": "print_timeout",
                },
            }
        )
        with patch.object(r, "run", return_value=(stream.encode(), b"")):
            with self.assertRaises(r.CommandTimeout):
                r.invoke("agy", "gemini-helium-medium", "patch", ".", lambda _: None)

    def test_error_classification_quota_transient_and_malformed(self):
        cases = [
            (
                b"",
                b'AGY_ERROR: {"short_error":"NON_RETRYABLE_QUOTA_EXCEEDED: weekly limit","retryable":false}\n',
                r.Limited,
            ),
            (
                b"",
                b'AGY_ERROR: {"short_error":"You have exhausted your quota on this model.","retryable":true}\n',
                r.Limited,
            ),
            (
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "ERROR",
                            "error": "Your AI credits balance is too low to continue.",
                            "finished_reason": "error",
                        },
                    }
                ).encode(),
                b"",
                r.Limited,
            ),
            (
                b"",
                b'AGY_ERROR: {"short_error":"UNAVAILABLE (code 503): overloaded","retryable":true}\n',
                r.Unavailable,
            ),
            (
                b"",
                b'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): rate limit","status":"RESOURCE_EXHAUSTED","error_code":429,"retryable":true}\n',
                r.Unavailable,
            ),
            (
                b"not-json-at-all\n",
                b"",
                r.InvalidReview,
            ),
            (
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "SUCCESS",
                            "structured_output": {"unexpected": []},
                        },
                    }
                ).encode(),
                b"",
                r.InvalidReview,
            ),
            (
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "ERROR",
                            "error": "conversation not found",
                            "finished_reason": "error",
                        },
                    }
                ).encode(),
                b"",
                r.Failure,
            ),
        ]
        for out, err, expected in cases:
            with self.subTest(expected=expected.__name__, out=out[:40], err=err[:40]):
                with patch.object(r, "run", return_value=(out, err)):
                    with self.assertRaises(expected) as caught:
                        r.invoke(
                            "agy", "gemini-helium-medium", "patch", ".", lambda _: None
                        )
                    self.assertIs(type(caught.exception), expected)

    def test_auth_accepts_bom_settings_and_rejects_model_provider(self):
        with tempfile.TemporaryDirectory() as home:
            cfg = Path(home) / ".gemini/antigravity-cli/settings.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_bytes(b'\xef\xbb\xbf{"useG1Credits":false}')
            with patch.object(Path, "home", return_value=Path(home)), patch.object(
                r, "run", return_value=(b"", b"")
            ):
                self.assertTrue(r.auth("agy", home))
                cfg.write_text('{"modelProvider":"gemini"}')
                self.assertFalse(r.auth("agy", home))


class AgyUsageAndCooldowns(unittest.TestCase):
    def test_usage_handles_single_bucket_and_informational_groups(self):
        payload = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {"name": "AI Credits", "description": "Informational only"},
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "remaining_fraction": 0.42,
                                    "reset_time": "2026-12-23T16:54:34Z",
                                }
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "remaining_fraction": 0.01}
                            ],
                        },
                    ]
                },
            },
        }
        with patch.object(r, "run", return_value=(json.dumps(payload).encode(), b"")):
            windows = routing.agy_usage(".")
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0][0], "gemini-weekly")
        self.assertAlmostEqual(windows[0][1], 0.42)

    def test_usage_fails_closed_when_remaining_fraction_omitted(self):
        payload = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [{"id": "gemini-weekly", "window": "weekly"}],
                        }
                    ]
                },
            },
        }
        with patch.object(r, "auth", return_value=True), patch.object(
            r, "run", return_value=(json.dumps(payload).encode(), b"")
        ):
            sig = routing.snapshot("agy:gemini-helium-medium", {}, 0.10, ".")
        self.assertEqual(sig["weight"], 0)
        self.assertEqual(sig["reason"], "quota unavailable")

    def test_service_error_and_limit_cooldowns_and_redaction(self):
        private = "DO-NOT-LOG-SECRET"
        for exc, label, min_wait, max_wait in (
            (r.Unavailable(private), "provider service error", 250, 350),
            (r.Limited(private), "usage limit reported", 1750, 1850),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as d:
                config = dict(
                    providers=["agy:gemini-helium-medium", "codex"], reserve=0.1
                )
                signals = {
                    "agy:gemini-helium-medium": dict(weight=0.8),
                    "codex": dict(weight=0.4),
                }
                with patch.object(
                    routing, "measure", return_value=signals
                ), patch.object(r, "invoke", side_effect=[exc, []]), patch.object(
                    routing.time, "monotonic", side_effect=[0, 12, 13, 15]
                ):
                    review = routing.dispatch(
                        config, Path(d), "patch", d, s.save, anchors=set()
                    )
                self.assertEqual(review["provider"], "codex")
                state = s.load(Path(d) / "routing.json")["agy:gemini-helium-medium"]
                self.assertEqual(state["reason"], f"{label} (12s)")
                remaining = state["until"] - s.time.time()
                self.assertGreater(remaining, min_wait)
                self.assertLess(remaining, max_wait)
                for file in Path(d).iterdir():
                    self.assertNotIn(private, file.read_text())


class PublishValidation(unittest.TestCase):
    def test_allows_technical_at_tokens_and_rejects_mentions(self):
        anchors = {("src/db.go", 42)}
        base = dict(
            path="src/db.go",
            line=42,
            severity="P1",
        )
        valid_details = [
            "A DSN such as postgresql://app_user:fixture@/example_db?host=/run/sql/example:region:instance,other.example&sslmode=disable bypasses fallback validation.",
            "Connecting with postgresql://app_user@db.example/example_db skips the socket check.",
            "Pin actions/checkout@0123456789abcdef0123456789abcdef01234567 and example/image@sha256:deadbeef to immutable digests.",
            "Masking serial-getty@.service fails when the template symlink already exists.",
        ]
        for detail in valid_details:
            with self.subTest(valid=detail[:40]):
                got = publish.validate([base | dict(detail=detail)], anchors)
                self.assertEqual(len(got), 1)

        rejected_details = [
            "@codex review again please",
            "Ask @alice to check this permission boundary.",
            "Triggered when (@team-sec) runs the migration script.",
            "Do not notify /@ops or -@admin on retry failure.",
            "See https://example.com/advisory for full exploit details.",
            "Visit www.example.com to reproduce this bug.",
        ]
        for detail in rejected_details:
            with self.subTest(rejected=detail[:40]):
                with self.assertRaises(r.Failure):
                    publish.validate([base | dict(detail=detail)], anchors)


if __name__ == "__main__":
    unittest.main()
