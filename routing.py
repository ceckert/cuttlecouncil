"""Only official CLI quota signals. No direct provider HTTP requests."""

import concurrent.futures
import datetime
import json
import os
import selectors
import subprocess
import hashlib
import time

import review as r
import publish

DEFAULT_HOLD = 30 * 60
BACKOFF = (120, 240, 480, 960, DEFAULT_HOLD)


def codex_usage(cwd):
    # The app server expects an initialization handshake and an open stdin.
    with subprocess.Popen(
        ["codex", "app-server", "--stdio"],
        cwd=cwd,
        env=r.environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc, selectors.DefaultSelector() as selector:

        def send(message):
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            proc.stdin.flush()

        try:
            selector.register(proc.stdout, selectors.EVENT_READ)
            send(
                dict(
                    id=1,
                    method="initialize",
                    params=dict(
                        clientInfo=dict(name="local_pr_supervisor", version="1.0")
                    ),
                )
            )
            pending = b""
            deadline = time.monotonic() + 18
            while selector.select(max(0, deadline - time.monotonic())):
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    event = json.loads(line)
                    if event.get("id") == 1 and "result" in event:
                        send(dict(method="initialized"))
                        send(dict(method="account/rateLimits/read", id=2))
                    elif event.get("id") == 2:
                        result = event["result"]
                        limits = (result.get("rateLimitsByLimitId") or {}).get(
                            "codex"
                        ) or result["rateLimits"]
                        if limits.get("rateLimitReachedType"):
                            return [("limited", 0, None)]
                        return [
                            (
                                str(w.get("windowDurationMins", k)),
                                1 - float(w["usedPercent"]) / 100,
                                w.get("resetsAt"),
                            )
                            for k in ("primary", "secondary")
                            if (w := limits.get(k))
                        ]
            raise r.Failure("no rate limits received")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def agy_usage(cwd):
    raw, _ = r.run(["agy", "usage", "--json"], cwd=cwd, env=r.environment(), timeout=20)
    response = json.loads(raw)
    if (
        response.get("status") != "SUCCESS"
        or response["command"].get("name") != "usage"
    ):
        raise r.Failure("usage unavailable")
    # Only route to the Gemini bucket. Third-party models have separate terms and quotas.
    buckets = {
        b["id"]: b for g in response["command"]["data"]["groups"] for b in g["buckets"]
    }
    result = []
    for key in ("gemini-weekly", "gemini-5h"):
        b = buckets[key]
        if b.get("disabled", False) is not False or type(
            b.get("remaining_fraction")
        ) not in (int, float):
            raise r.Failure("quota bucket unavailable")
        reset = b.get("reset_time")
        result.append(
            (
                key,
                float(b["remaining_fraction"]),
                datetime.datetime.fromisoformat(reset).timestamp() if reset else None,
            )
        )
    return result


def snapshot(selection, state, reserve, cwd):
    provider, _, model = selection.partition(":")
    now = time.time()
    if state.get("until", 0) > now:
        return dict(
            weight=0, reason=state.get("reason", "cooldown"), until=state["until"]
        )
    try:
        if not r.auth(provider, cwd, report_timeout=True):
            return dict(weight=0, reason="login unavailable")
        if provider == "claude":
            # Claude reports warnings and resets on actual calls, often no utilization.
            # Never present this scheduling weight as a measured balance.
            limit = state.get("limit", {})
            if limit.get("reset", 0) > now and "remaining" in limit:
                windows = [("last event", limit["remaining"], limit["reset"])]
            else:
                return dict(weight=0.35, reason="event-based, remaining quota unknown")
        elif provider == "codex":
            windows = codex_usage(cwd)
        else:
            if not model.startswith("gemini-"):
                raise r.Failure("unmapped model")
            windows = agy_usage(cwd)
        if not windows or any(not 0 <= v <= 1 for _, v, _ in windows):
            raise r.Failure("invalid quota")
        remaining = min(v for _, v, _ in windows)
        weight = max(0, remaining - reserve)
        signal = dict(
            weight=weight,
            remaining=remaining,
            windows=windows,
            reason="ready" if weight else "reserve reached",
        )
        exhausted = [reset for _, left, reset in windows if left == 0]
        if exhausted:
            signal["reason"] = "quota exhausted"
            if all(isinstance(t, (int, float)) and t > now for t in exhausted):
                signal["until"] = max(exhausted)
        return signal
    except r.CommandTimeout:
        return dict(weight=0, reason="status check timed out")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, r.Failure):
        return dict(weight=0, reason="quota unavailable")


def measure(config, state, cwd):
    pool = config["providers"]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        futures = {
            p: executor.submit(snapshot, p, state.get(p, {}), config["reserve"], cwd)
            for p in pool
        }
        return {p: f.result() for p, f in futures.items()}


def choose(state, signals):
    # Smooth weighted round robin. Do not accumulate catch-up credits while offline.
    available = {}
    for provider, signal in signals.items():
        entry = state.setdefault(provider, {})
        if signal["weight"] > 0:
            entry["score"] = entry.get("score", 0) + signal["weight"]
            available[provider] = entry["score"]
        else:
            entry["score"] = 0
    if not available:
        return None
    selected = max(available, key=available.get)
    state[selected]["score"] -= sum(s["weight"] for s in signals.values())
    return selected


def claude_event(entry, info, reserve):
    now = time.time()
    reset = info.get("resetsAt")
    reset = (
        reset if isinstance(reset, (int, float)) and reset > now else now + DEFAULT_HOLD
    )
    used = info.get("utilization")
    if isinstance(used, (int, float)) and 0 <= used <= 1:
        entry["limit"] = dict(remaining=1 - used, reset=reset)
    if (
        info.get("status") in ("allowed_warning", "rejected")
        or info.get("errorCode") == "credits_required"
        or info.get("isUsingOverage")
        or (entry.get("limit", {}).get("remaining", 1) <= reserve)
    ):
        entry.update(
            until=max(reset, entry.get("until", 0)),
            reason="Claude usage warning or limit",
        )


def failure_reason(exc, validating):
    # Provider output and exception strings can contain patch text or credentials.
    # This label reaches quota, saved routing state and the menu bar.
    if validating:
        return "finding failed validation"
    if isinstance(exc, r.CommandTimeout):
        return "review timed out"
    if isinstance(
        exc, (r.InvalidReview, ValueError, TypeError, KeyError, AttributeError)
    ):
        return "malformed review response"
    if isinstance(exc, OSError):
        return "CLI I/O error"
    return "CLI rejected or failed the review"


def record_failure(entry, exc, validating, digest, duration):
    now = time.time()
    failures = entry.get("failures", 0) + 1
    reason = failure_reason(exc, validating)
    entry.update(failures=failures, last_failure=reason, last_duration=duration)
    if entry.get("until", 0) > now:
        return  # A provider event takes precedence over any local penalty.
    if isinstance(exc, publish.InvalidLocation):
        entry.setdefault("blocked_reviews", {})[digest] = now + DEFAULT_HOLD
        return
    delay = DEFAULT_HOLD
    if isinstance(exc, (r.CommandTimeout, r.InvalidReview)) or validating:
        delay = BACKOFF[min(failures, len(BACKOFF)) - 1]
    entry.update(until=now + delay, reason=f"{reason} ({duration}s)")


def apply_signals(state, signals, digest, notify):
    now = time.time()
    for key, signal in signals.items():
        entry = state.setdefault(key, {})
        previous = entry.get("last", {})
        entry.update(last=signal, checked_at=now)
        reason = signal.get("reason")
        if "remaining" in signal:
            # Display only. Never authorize a call from a cached balance.
            entry["last_quota"] = dict(remaining=signal["remaining"], time=now)
        if reason == "login unavailable":
            entry.pop("last_quota", None)
            if previous.get("reason") != reason and notify:
                notify(f"{key} login unavailable — check cuttlecouncil doctor")
        if signal.get("until", 0) > now:
            entry.update(until=signal["until"], reason=reason)
        blocked = entry.get("blocked_reviews", {})
        if blocked:
            entry["blocked_reviews"] = {k: t for k, t in blocked.items() if t > now}
            if digest in entry["blocked_reviews"]:
                # Never present a patch-specific exclusion as a provider outage.
                signals[key] = dict(signal, weight=0)


def dispatch(
    config,
    root,
    prompt,
    cwd,
    save,
    *,
    effort="medium",
    preferred=None,
    excluded=(),
    anchors=None,
    scope="",
    notify=None,
):
    pool = [p for p in config["providers"] if p.split(":")[0] not in excluded]
    if not pool:
        raise Deferred("no distinct provider available")
    digest = hashlib.sha256(
        (scope + "\0" + effort + "\0" + prompt).encode()
    ).hexdigest()
    cache = root / (digest + ".review.json")
    if cache.exists():
        cached = json.loads(cache.read_text())
        if cached["provider"] in pool:
            if anchors is not None:
                publish.validate(cached["findings"], anchors)
            return cached
    file = root / "routing.json"
    state = json.loads(file.read_text()) if file.exists() else {}
    signals = measure(dict(config, providers=pool), state, cwd)
    if not excluded:
        save(root / "quota.json", dict(time=time.time(), providers=signals))
    apply_signals(state, signals, digest, notify)
    for key, signal in signals.items():
        if key.split(":")[0] == preferred:
            signals[key] = dict(signal, weight=signal["weight"] * 1.75)
    for _ in range(len(signals)):
        if (root / "paused").exists():
            break
        selected = choose(state, signals)
        save(file, state)
        if selected is None:
            break
        entry = state[selected]
        day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        with (root / (day + ".attempts")).open("a") as ledger:
            print(selected, digest, file=ledger)

        def on_event(info):
            claude_event(entry, info, config["reserve"])
            save(file, state)

        started = time.monotonic()
        validating = False
        try:
            provider, _, model = selected.partition(":")
            metadata = {}
            result = r.invoke(provider, model, prompt, cwd, on_event, metadata, effort)
            if anchors is not None:
                validating = True
                result = publish.validate(result, anchors)
        except (
            r.Failure,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ) as exc:
            record_failure(
                entry, exc, validating, digest, round(time.monotonic() - started)
            )
            save(file, state)
            signals[selected] = dict(weight=0)
            continue
        entry.update(
            last_success=time.time(),
            last_duration=round(time.monotonic() - started),
            failures=0,
        )
        save(file, state)
        response = dict(provider=selected, findings=result, metadata=metadata)
        save(cache, response)
        return response
    raise Deferred("no eligible subscription available")


class Deferred(r.Failure):
    pass
