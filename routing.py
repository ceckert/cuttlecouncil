"""Only official CLI quota signals. No direct provider HTTP requests."""

import concurrent.futures
import datetime
import json
import os
import selectors
import statistics
import subprocess
import hashlib
import time
import threading

import review as r
import publish
import replanning

COOLDOWN_GRACE = 5
DEFAULT_HOLD = 30 * 60
SERVICE_BACKOFF = (300, 600, 1200, DEFAULT_HOLD)
RESPONSE_BACKOFF = (120, 240, 480, 960, DEFAULT_HOLD)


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
                                (100 - float(w["usedPercent"])) / 100,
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


def agy_usage(cwd, *, timeout=20):
    raw, _ = r.run(["agy", "usage", "--json"], cwd=cwd, env=r.environment(), timeout=timeout)
    response = json.loads(raw)
    if (
        response.get("status") != "SUCCESS"
        or response["command"].get("name") != "usage"
    ):
        raise r.Failure("usage unavailable")
    # Only route to the Gemini bucket. Third-party models have separate terms and quotas.
    buckets = {
        b["id"]: b
        for g in response["command"]["data"]["groups"]
        for b in (g.get("buckets") or [])
        if isinstance(b, dict) and "id" in b
    }
    result = []
    for key in ("gemini-weekly", "gemini-5h"):
        if key not in buckets:
            continue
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
    if not result:
        raise r.Failure("usage unavailable")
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
    """Keep a measured subscription warning routable, never clear an active hold."""
    now = time.time()

    def future(value):
        return type(value) in (int, float) and now < value < float("inf")

    reset = info.get("resetsAt")
    fallback = reset if future(reset) else now + DEFAULT_HOLD
    unified = info.get("unifiedWindows", {})
    windows = [info]
    if isinstance(unified, dict):
        windows.extend(w for w in unified.values() if isinstance(w, dict))
    malformed = not isinstance(unified, dict) or len(windows) != 1 + len(unified)

    measured = []
    blocked_until = []
    warning = False
    hard_stop = False
    for window in windows:
        status = window.get("status")
        expiry = window.get("resetsAt", reset)
        deadline = expiry if future(expiry) else fallback
        used = window.get("utilization")
        valid = type(used) in (int, float) and 0 <= used <= 1
        if valid:
            # 1 - 0.97 is slightly greater than 0.03 in binary floating point.
            remaining = round(1 - used, 12)
            measured.append((remaining, deadline))
            if remaining <= reserve:
                blocked_until.append(deadline)
        if not valid or not future(expiry):
            malformed = True

        if status == "allowed_warning":
            warning = True
        if (
            status == "rejected"
            or window.get("errorCode") == "credits_required"
            or window.get("isUsingOverage")
        ):
            hard_stop = True
            blocked_until.append(deadline)

    if measured:
        left, expiry = min(measured, key=lambda item: (item[0], -item[1]))
        entry["limit"] = dict(remaining=left, reset=expiry)
    elif entry.get("limit", {}).get("remaining", 1) <= reserve:
        blocked_until.append(fallback)

    # overageStatus describes access to credits, not subscription eligibility.
    # A previous balance alone is never evidence for a new warning.
    unsafe_warning = warning and (
        malformed
        or info.get("isUsingOverage") is not False
        or info.get("overageEnabled") is not False
        or any(w.get("errorCode") or w.get("overageEnabled") for w in windows)
        or any(
            w.get("status") not in (None, "allowed", "allowed_warning") for w in windows
        )
    )
    if blocked_until or unsafe_warning:
        reason = "Claude reserve reached"
        if hard_stop:
            reason = "Claude rejection or overage"
        elif unsafe_warning:
            reason = "Claude warning without confirmed safe quota"
        entry.update(
            until=max(fallback, entry.get("until", 0), *blocked_until),
            reason=reason,
        )


def failure_reason(exc, validating):
    # Provider output and exception strings can contain patch text or credentials.
    # This label reaches quota, saved routing state and the menu bar.
    if isinstance(exc, publish.UnverifiedEvidence):
        return "unverified finding evidence"
    if validating:
        return "finding failed validation"
    if isinstance(exc, r.CommandTimeout):
        stage = {True: " mid-response", False: " before a response"}
        return ("review stalled" if exc.stalled else "review timed out") + stage.get(
            exc.responding, ""
        )
    if isinstance(exc, r.Limited):
        return "usage limit reported"
    if isinstance(exc, r.Unavailable):
        return "provider service error"
    if isinstance(
        exc, (r.InvalidReview, ValueError, TypeError, KeyError, AttributeError)
    ):
        return "malformed review response"
    if isinstance(exc, OSError):
        return "CLI I/O error"
    return "CLI rejected or failed the review"


def record_failure(entry, exc, validating, digest, duration):
    now = time.time()
    failures = entry.get("failures", entry.get("strikes", 0)) + 1
    reason = failure_reason(exc, validating)
    entry.update(failures=failures, last_failure=reason, last_duration=duration)
    if entry.get("until", 0) > now:
        return  # A provider event takes precedence over any local penalty.
    if isinstance(exc, (publish.InvalidLocation, publish.UnverifiedEvidence)):
        entry.setdefault("blocked_reviews", {})[digest] = now + DEFAULT_HOLD
        return
    if isinstance(exc, (r.CommandTimeout, r.Unavailable)):
        # Keep the existing timeout streak across supervisor upgrades.
        strikes = entry.get("strikes", 0)
        delay = SERVICE_BACKOFF[min(strikes, len(SERVICE_BACKOFF) - 1)]
        entry["strikes"] = strikes + 1
    elif isinstance(exc, r.InvalidReview) or validating:
        delay = RESPONSE_BACKOFF[min(failures, len(RESPONSE_BACKOFF)) - 1]
    else:
        delay = DEFAULT_HOLD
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


# The supervisor file lock admits a single batch. Within that batch serialize
# admission and state writes, never the remote review itself. A busy subscription
# is still eligible later, so wait for it before dropping an optional role.
_changed = threading.Condition()
_running = {}  # provider family -> review digest


def read_state(file):
    return json.loads(file.read_text()) if file.exists() else {}


def latency_bucket(effort, size):
    return (
        f"{effort}:{'small' if size < 10000 else 'medium' if size < 40000 else 'large'}"
    )


def favor_speed(state, signals, bucket):
    # Compare recent successes at similar effort and input size. A zero
    # quota weight stays zero and a new model gets its ordinary fair share.
    cutoff = time.time() - 86400
    typical = {}
    for key, signal in signals.items():
        history = state.get(key, {}).get("latency", {}).get(bucket, [])
        seconds = [value for when, value in history if when >= cutoff and value > 0]
        if signal["weight"] > 0 and len(seconds) >= 3:
            typical[key] = statistics.median(seconds)
    if len(typical) < 2:
        return
    reference = statistics.median(typical.values())
    for key, seconds in typical.items():
        signal = signals[key]
        signals[key] = dict(
            signal, weight=signal["weight"] * min(1.15, max(0.85, reference / seconds))
        )


def wait_for_cooldown(root, state, signals, digest, eligible):
    """Under _changed, allow one fresh probe when the nearest hold ends soon."""
    deadlines = [
        signal["until"]
        for key, signal in signals.items()
        if "until" in signal and digest not in state[key].get("blocked_reviews", {})
    ]
    if not deadlines:
        return False
    delay = min(deadlines) - time.time()
    if delay > COOLDOWN_GRACE:
        return False
    # A slow sibling probe can already have consumed the entire delay.
    if delay > 0:
        busy = {key.partition(":")[0] for key in eligible if key not in signals}
        _changed.wait_for(
            lambda: (root / "paused").exists() or not busy.issubset(_running),
            timeout=delay,
        )
    return True


def reserve(
    config, root, pool, cwd, save, digest, preferred, anchors, notify, bucket, claimed,
    *, allow_cache=True,
):
    file = root / "routing.json"
    cache = root / (digest + ".review.json")
    rechecked = False
    with _changed:
        while not (root / "paused").exists():
            # Reserve a family for the entire chunk, including cache hits.
            # Failures release their claim before another provider is tried.
            eligible = [p for p in pool if p.partition(":")[0] not in claimed]
            if not eligible:
                raise Deferred("no distinct provider available")
            if allow_cache and cache.exists():
                cached = read_state(cache)
                # A verified cache entry is bound to the full prompt and scope.
                if cached["provider"] in eligible and (
                    not isinstance(anchors, dict)
                    or cached.get("evidence_checked") is True
                ):
                    if anchors is not None:
                        publish.validate(cached["findings"], anchors)
                    claimed.add(cached["provider"].partition(":")[0])
                    return None, cached

            free = [p for p in eligible if p.partition(":")[0] not in _running]
            if not free or digest in _running.values():
                _changed.wait()
                continue

            state = read_state(file)
            measured = measure(dict(config, providers=free), state, cwd)
            signals = {key: measured[key] for key in free}
            if free == config["providers"]:
                save(root / "quota.json", dict(time=time.time(), providers=signals))
            apply_signals(state, signals, digest, notify)
            for key, signal in signals.items():
                if key.partition(":")[0] == preferred:
                    signals[key] = dict(signal, weight=signal["weight"] * 1.75)
            favor_speed(state, signals, bucket)
            selected = choose(state, signals)
            save(file, state)
            if (root / "paused").exists():
                break
            if selected is not None:
                claimed.add(selected.partition(":")[0])
                _running[selected.partition(":")[0]] = digest
                return selected, None
            if not rechecked and wait_for_cooldown(
                root, state, signals, digest, eligible
            ):
                rechecked = True
                continue
            if len(free) == len(eligible):
                break
            # Re-read state and probe again after a busy provider finishes.
            _changed.wait()
    raise Deferred("no eligible subscription available")


def prompt_digest(scope, effort, prompt):
    return hashlib.sha256((scope + "\0" + effort + "\0" + prompt).encode()).hexdigest()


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
    claimed=None,
    anchors=None,
    scope="",
    notify=None,
    guard=None,
    timing=None,
    claim_evidence_retry=None,
    activity=None,
    admitted=None,
    trace=None,
):
    pool = [p for p in config["providers"] if p.split(":")[0] not in excluded]
    if not pool:
        raise Deferred("no distinct provider available")
    digest = prompt_digest(scope, effort, prompt)
    recovery = None
    tried_siblings = False
    if claimed is None:
        claimed = set()
    while pool:
        if activity:
            activity(stage="Selecting provider")
        # The failed family has been removed from pool. Prefer a fresh
        # family, but a full panel may have claimed every alternative.
        # A verification call then gets a private claim set. Never release
        # a sibling's primary claim or bypass the global in-flight lock.
        if recovery:
            with _changed:
                if all(key.partition(":")[0] in claimed for key in pool):
                    tried_siblings = True
                    claimed = set()
        try:
            selected, cached = reserve(
                config,
                root,
                pool,
                cwd,
                save,
                digest,
                preferred,
                anchors,
                notify,
                latency_bucket(effort, len(prompt.encode())),
                claimed,
                allow_cache=recovery is None,
            )
        except Deferred:
            # The unclaimed alternatives may all be on hold. A sibling
            # family can still verify the same lines independently. This
            # retries admission only, never a spent verification call.
            if (
                recovery
                and not tried_siblings
                and claimed
                and not (root / "paused").exists()
            ):
                with _changed:
                    pool = [key for key in pool if key.partition(":")[0] in claimed]
                tried_siblings = True
                claimed = set()
                continue
            if recovery:
                raise recovery
            raise
        if cached is not None:
            if trace is not None:
                trace.update(digest=digest, cached=True)
            return cached
        provider = selected.partition(":")[0]
        response = None
        try:
            # A provider wait or failover may span a background GitHub poll.
            if guard:
                guard()
            if admitted:
                admitted()
            if activity:
                activity(
                    stage="Evidence retry" if recovery else "Reviewing",
                    provider=selected,
                )
            response = attempt(
                config,
                root,
                selected,
                prompt,
                cwd,
                save,
                digest,
                effort,
                anchors,
                timing,
                recovery,
            )
            if response is not None:
                if trace is not None:
                    trace.update(digest=digest, cached=False)
                return response
            if recovery:
                raise recovery
        except publish.UnverifiedEvidence as exc:
            if recovery or not exc.locations or not claim_evidence_retry:
                raise
            if not claim_evidence_retry():
                raise
            prompt = replanning.prepare_repair(timing, prompt, anchors, exc, cwd)
            # A narrow answer never satisfies a future full review, even on
            # the same revision. Keep separate provider exclusions and metrics.
            digest = prompt_digest("citation:" + digest, effort, prompt)
            recovery = exc
        except Deferred:
            if recovery:
                raise recovery
            raise
        finally:
            with _changed:
                if response is None:
                    claimed.discard(provider)
                del _running[provider]
                _changed.notify_all()
        pool = [key for key in pool if key.partition(":")[0] != provider]
    if recovery:
        raise recovery
    raise Deferred("no eligible subscription available")


def attempt(
    config,
    root,
    selected,
    prompt,
    cwd,
    save,
    digest,
    effort,
    anchors,
    timing=None,
    recovery=None,
):
    provider, _, model = selected.partition(":")
    file = root / "routing.json"
    day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    with _changed:
        if (root / "paused").exists():
            raise Deferred("reviews paused")
        with (root / (day + ".attempts")).open("a") as ledger:
            print(selected, digest, file=ledger)

    def on_event(info):
        with _changed:
            state = read_state(file)
            claude_event(state[selected], info, config["reserve"])
            save(file, state)

    attempt_id = os.urandom(32).hex()
    started = time.monotonic()
    validating = False
    metadata = {}
    failure = None
    try:
        if recovery and timing is not None and "focused_bytes" in timing.get("citation_repair", {}):
            timing["citation_repair"]["attempted"] = True
        result = r.invoke(provider, model, prompt, cwd, on_event, metadata, effort)
        if anchors is not None:
            validating = True
            if recovery:
                result = replanning.check_repair(anchors, recovery, result)
            else:
                if isinstance(anchors, dict):
                    publish.verify_evidence(result, anchors)
                result = publish.validate(result, anchors, unique=False)
    except (r.Failure, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        failure = exc
    duration = round(time.monotonic() - started)

    if timing is not None:
        timing["model"] = timing.get("model", 0) + duration
        timing["calls"] = timing.get("calls", 0) + 1
        if isinstance(failure, r.InvalidReview):
            timing["malformed"] = timing.get("malformed", 0) + 1

    # Other providers may have written cooldowns or usage while the CLI ran.
    with _changed:
        state = read_state(file)
        entry = state[selected]
        response = None
        if failure is not None:
            record_failure(entry, failure, validating, digest, duration)
            label = entry["last_failure"]
        else:
            entry.update(last_success=time.time(), last_duration=duration, failures=0)
            entry.pop("strikes", None)
            history = entry.setdefault("latency", {}).setdefault(
                latency_bucket(effort, len(prompt.encode())), []
            )
            history.append([round(time.time()), max(1, duration)])
            del history[:-9]
            response = dict(
                provider=selected,
                findings=result,
                metadata=metadata,
                attempt_id=attempt_id,
                seconds=duration,
            )
            if isinstance(anchors, dict):
                response["evidence_checked"] = True
            if recovery is None:
                save(root / (digest + ".review.json"), response)
            label = "reviewed"
        save(file, state)
        row = dict(
            attempt_id=attempt_id,
            time=round(time.time()),
            provider=selected,
            digest=digest,
            effort=effort,
            bytes=len(prompt.encode()),
            seconds=duration,
            outcome=label,
        )
        with (root / (day + ".outcomes")).open("a") as log:
            print(json.dumps(row), file=log)
    if isinstance(failure, publish.UnverifiedEvidence):
        raise failure
    return response


class Deferred(r.Failure):
    pass
