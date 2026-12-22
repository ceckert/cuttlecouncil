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
    if response.get("status") != "SUCCESS":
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
        if not r.auth(provider, cwd):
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
        return dict(
            weight=weight,
            remaining=remaining,
            windows=windows,
            reason="ready" if weight else "reserve reached",
        )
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
        entry["last"] = signal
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

    def future(value, fallback):
        ok = isinstance(value, (int, float)) and value > now
        return value if ok else fallback

    reset = future(info.get("resetsAt"), now + 1800)
    # Utilization arrives on the event itself or per window, depending on the
    # CLI version. The fullest window decides how much of the plan remains.
    windows = [info]
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        windows += [w for w in unified.values() if isinstance(w, dict)]
    measured = [
        (w["utilization"], future(w.get("resetsAt"), reset))
        for w in windows
        if isinstance(w.get("utilization"), (int, float))
        and not isinstance(w["utilization"], bool)
        and 0 <= w["utilization"] <= 1
    ]
    if measured:
        used, window_reset = max(measured)
        entry["limit"] = dict(remaining=1 - used, reset=window_reset)
        if 1 - used <= reserve:
            reset = max(reset, window_reset)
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


def cooldown(exc, entry):
    # A local timeout or a service error says nothing about remaining quota, so
    # it must not sideline a provider like an exhausted plan. Each repeat still
    # doubles the pause, because a killed call has already spent usage.
    if isinstance(exc, (r.CommandTimeout, r.Unavailable)):
        entry["strikes"] = entry.get("strikes", 0) + 1
        return min(1800, 300 * 2 ** (entry["strikes"] - 1))
    return 1800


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

        def outcome(label, seconds):
            # Fixed labels and sizes only. Enough to diagnose a failure later
            # without keeping the prompt or any CLI output.
            row = dict(
                time=round(time.time()),
                provider=selected,
                digest=digest,
                effort=effort,
                bytes=len(prompt.encode()),
                seconds=seconds,
                outcome=label,
            )
            with (root / (day + ".outcomes")).open("a") as log:
                print(json.dumps(row), file=log)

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
            # No rapid retries on the same provider, including on timeouts.
            reason = failure_reason(exc, validating)
            duration = round(time.monotonic() - started)
            if entry.get("until", 0) <= time.time():
                entry.update(
                    until=time.time() + cooldown(exc, entry),
                    reason=f"{reason} ({duration}s)",
                )
            save(file, state)
            outcome(reason, duration)
            signals[selected] = dict(weight=0, reason=entry["reason"])
            continue
        response = dict(provider=selected, findings=result, metadata=metadata)
        save(cache, response)
        if entry.pop("strikes", None):
            save(file, state)
        outcome("reviewed", round(time.monotonic() - started))
        return response
    raise Deferred("no eligible subscription available")


class Deferred(r.Failure):
    pass
