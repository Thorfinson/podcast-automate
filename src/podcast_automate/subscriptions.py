"""Subscription quota snapshots and the per-call provider rule. Never credentials, never raw model output.

The store lives at ``~/.podcast-automate/subscriptions.json`` (override: ``PLA_SUBSCRIPTIONS_STORE``).
It holds the last Codex rate-limit snapshot, the last Claude login facts, the last Claude rate-limit
event, any active Claude block and, per subscription, a short-lived note when a call found it unusable
(login, plan, CLI version). Workers, the Studio server and the status monitor share it through
the lock file next to it. Codex can report its windows before a call; Claude cannot, so a Claude
block starts with the first limit error and ends at the reset time that error named.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .call_activity import clean_status
from .claude_code import (FIRST_PARTY, MINIMUM_CLI_VERSION, claude_block_window, claude_command, claude_environment,
                          format_local, login_status, parse_version, subscription_login, version_text)
from .codex import executable_command, subscription_environment
from .codex_stream import read_rate_limits
from .errors import AppError
from .logs import logger
from .process import run_process
from .storage import file_lock, read_text, write_json

CODEX_CACHE_SECONDS = 120
LOGIN_CACHE_SECONDS = 600
QUERY_TIMEOUT = 20
# How long a subscription whose call found it unusable (login, plan, CLI version) is passed over by the automatic
# rule before it is checked again; as long as a cached login is trusted.
UNAVAILABLE_SECONDS = LOGIN_CACHE_SECONDS
# The first automatic resume after a pause without a known reset waits this long; each further one twice as long.
RETRY_BACKOFF_SECONDS = 1800
WINDOW_LABELS = {10080: "Wochenfenster", 300: "5-Stunden-Fenster"}
REASON_LABELS = {
    "codex_missing": "Codex CLI nicht gefunden", "claude_missing": "Claude Code nicht gefunden",
    "missing_executable": "CLI nicht startbar", "authentication_required": "nicht angemeldet",
    "subscription_required": "keine Abo-Anmeldung", "timeout": "Kontingentabfrage ohne Antwort",
    "codex_failed": "Codex-Aufruf oder Kontingentabfrage fehlgeschlagen", "claude_failed": "Claude-Aufruf fehlgeschlagen",
    "rate_limit_reached": "Limit erreicht",
    "window_exhausted": "Fenster ausgeschöpft", "spend_control_reached": "Ausgabengrenze erreicht",
    "usage_not_allowed": "Nutzung derzeit nicht erlaubt", "weekly_limit": "Wochenlimit",
    "opus_limit": "Opus-Limit", "session_limit": "Sitzungslimit", "unclear_limit": "Limit",
    "five_hour": "5-Stunden-Fenster", "seven_day": "Wochenfenster", "unsupported_version": "CLI zu alt",
    "claude_version": "CLI zu alt", "codex_version": "CLI zu alt",
    "unsupported_claude_launcher": "CLI nicht startbar",
    "unsupported_codex_launcher": "CLI nicht startbar",
}
_refresh = threading.Lock()


def store_path() -> Path:
    override = os.environ.get("PLA_SUBSCRIPTIONS_STORE")
    return Path(override) if override else Path.home() / ".podcast-automate" / "subscriptions.json"


def read_store() -> dict:
    # Through the retry that outlasts another process renaming the store onto itself: a read that failed on that
    # instant returned {}, which hid an active block (2026-10-02).
    try:
        data = json.loads(read_text(store_path()))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def update_store(section: str, values: dict, *, remove=(), remove_if=None) -> dict:
    """``remove_if`` decides under the lock whether each key of ``remove`` goes, from its current value."""
    path = store_path()
    with file_lock(path.with_name(".subscriptions.lock"), timeout=10):
        data = read_store()
        current = data.get(section) if isinstance(data.get(section), dict) else {}
        current.update(values)
        for key in remove:
            if remove_if is None or remove_if(current.get(key)):
                current.pop(key, None)
        data[section] = current
        data["version"] = 1
        write_json(path, data)
    return current


def remember(section: str, values: dict) -> None:
    """Cache what a check just found. The answer counts without the cache: a store that is busy or cannot be written
    never stops the choice it was asked for (review 2026-12-23)."""
    try:
        update_store(section, values)
    except (AppError, OSError) as exc:
        logger("subscriptions").warning("Kontingentstand nicht gespeichert (%s): %s",
                                        getattr(exc, "code", type(exc).__name__), exc)


def iso_at(seconds) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def iso_from_epoch(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return iso_at(value)


def parse_iso(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def local_text(value) -> str | None:
    parsed = parse_iso(value)
    return format_local(parsed) if parsed else None


def normalize_codex_limits(raw: dict, *, checked_at: str) -> dict:
    """Public quota facts from ``account/read`` and ``account/rateLimits/read``; no IDs or e-mail."""
    account = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    limits = raw.get("rate_limits") if isinstance(raw.get("rate_limits"), dict) else {}
    plan = account.get("planType") if isinstance(account.get("planType"), str) else None
    if account.get("type") != "chatgpt":
        return {"provider": "codex_cli", "available": False, "usable": False, "reason": "subscription_required",
                "plan": plan, "windows": [], "resets_at": None, "checked_at": checked_at}
    top = limits.get("rateLimits") if isinstance(limits.get("rateLimits"), dict) else {}
    by_id = limits.get("rateLimitsByLimitId") if isinstance(limits.get("rateLimitsByLimitId"), dict) else {}
    named = {name: entry for name, entry in by_id.items() if isinstance(entry, dict)} or ({"codex": top} if top else {})
    # The account's own limit is ``codex``; the server may list meters of other models beside it, and a spent one of
    # those says nothing about this limit.
    decisive = {"codex"} if "codex" in named else set(named)
    windows, spent, reached, spend = [], [], None, False
    for name_, entry in named.items():
        decides = name_ in decisive
        plan = entry.get("planType") if decides and isinstance(entry.get("planType"), str) else plan
        first = len(windows)
        reached = reached or (entry.get("rateLimitReachedType")
                              if decides and isinstance(entry.get("rateLimitReachedType"), str) else None)
        spend = spend or (decides and bool(entry.get("spendControlReached")))
        for name in ("primary", "secondary"):
            window = entry.get(name)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            minutes = window.get("windowDurationMins")
            windows.append({"limit": entry.get("limitId") if isinstance(entry.get("limitId"), str) else "codex",
                            "name": name,
                            "used_percent": used if isinstance(used, (int, float)) and not isinstance(used, bool) else None,
                            "window_minutes": minutes if isinstance(minutes, int) and not isinstance(minutes, bool) else None,
                            "resets_at": iso_from_epoch(window.get("resetsAt"))})
        if decides:
            spent.extend(windows[first:])
    exhausted = [w for w in spent if w["used_percent"] is not None and w["used_percent"] >= 100]
    allowed = limits.get("ordinaryUsageAllowed")
    available = not exhausted and not reached and not spend and allowed is not False
    # Codex works again once every spent window is reset: the latest of them. A block that names no spent window ends
    # at the earliest reset. Before (review 2026-12-23), a spent week beside a spent five-hour window named the latter's.
    resets = sorted((w["resets_at"] for w in (exhausted or spent) if w["resets_at"]), reverse=bool(exhausted))
    reason = None if available else (reached or ("spend_control_reached" if spend else None) or
                                     ("window_exhausted" if exhausted else "usage_not_allowed"))
    return {"provider": "codex_cli", "available": available, "usable": True, "reason": reason, "plan": plan,
            "windows": windows, "resets_at": resets[0] if resets and not available else None,
            "checked_at": checked_at}


def codex_quota(settings, *, refresh=False, clock=time.time) -> dict:
    """Cached rate-limit snapshot, re-read at most every two minutes unless ``refresh`` is set."""
    def fresh():
        cached = read_store().get("codex_cli") or {}
        snapshot = cached.get("snapshot")
        if (not refresh and isinstance(snapshot, dict) and
                clock() - float(cached.get("checked_epoch") or 0) < CODEX_CACHE_SECONDS):
            return snapshot
        return None

    snapshot = fresh()
    if snapshot is not None:
        return snapshot
    with _refresh:
        snapshot = fresh()
        if snapshot is not None:
            return snapshot
        checked_at = iso_at(clock())
        try:
            raw = read_rate_limits(executable_command(settings.codex_executable), env=subscription_environment(),
                                   timeout=QUERY_TIMEOUT)
            snapshot = normalize_codex_limits(raw, checked_at=checked_at)
        except AppError as exc:
            snapshot = {"provider": "codex_cli", "available": False, "usable": False, "reason": exc.code,
                        "plan": None, "windows": [], "resets_at": None, "checked_at": checked_at}
        remember("codex_cli", {"checked_at": checked_at, "checked_epoch": clock(), "snapshot": snapshot})
        return snapshot


def claude_login(*, refresh=False, clock=time.time) -> dict:
    """Installed CLI version and login method, cached for ten minutes; nothing personal is kept."""
    cached = read_store().get("claude_code") or {}
    login = cached.get("login")
    if (not refresh and isinstance(login, dict) and
            clock() - float(cached.get("login_epoch") or 0) < LOGIN_CACHE_SECONDS):
        return login
    checked_at = iso_at(clock())
    try:
        command = claude_command()
        status = login_status(command, timeout=QUERY_TIMEOUT)
        version = run_process(command + ["--version"], timeout=QUERY_TIMEOUT, env=claude_environment())
        parsed = parse_version(version.stdout) if version.returncode == 0 else None
        login = {"installed": True, **status, "cli_version": version_text(parsed),
                 "version_supported": parsed is not None and parsed >= MINIMUM_CLI_VERSION,
                 "error": None, "checked_at": checked_at}
    except AppError as exc:
        login = {"installed": exc.code != "claude_missing", "logged_in": False, "auth_method": None,
                 "subscription": None, "api_provider": None, "cli_version": None, "version_supported": False,
                 "error": exc.code, "checked_at": checked_at}
    remember("claude_code", {"login": login, "login_epoch": clock()})
    return login


def claude_quota_state(*, clock=time.time) -> dict | None:
    """The active block entry, or None once its ``blocked_until`` has passed."""
    block = (read_store().get("claude_code") or {}).get("block")
    if not isinstance(block, dict):
        return None
    until = parse_iso(block.get("blocked_until"))
    if until is None or until.timestamp() <= clock():
        return None
    return block


def claude_extra_usage() -> bool:
    """Whether the user bought Claude usage beyond the subscription's windows (the settings page's switch,
    2026-10-03). While it is on, a noted Claude block is passed over and every call tries Claude: a call refused
    anyway costs one failed attempt, after which the run moves to Codex or pauses as before."""
    return (read_store().get("claude_code") or {}).get("extra_usage") is True


def set_claude_extra_usage(enabled: bool) -> bool:
    update_store("claude_code", {"extra_usage": bool(enabled)})
    return claude_extra_usage()


def claude_quota(*, refresh=False, clock=time.time) -> dict:
    login = claude_login(refresh=refresh, clock=clock)
    extra = claude_extra_usage()
    block = None if extra else claude_quota_state(clock=clock)
    # A login with another API provider (Bedrock, Vertex, Foundry) would not run on the subscription (review 2026-11-14).
    first_party = login.get("api_provider") in FIRST_PARTY
    subscribed = subscription_login(login.get("auth_method"))
    usable = (bool(login.get("logged_in")) and subscribed and first_party
              and bool(login.get("version_supported")))
    if usable:
        reason = (block.get("reason") or "unclear_limit") if block else None
    elif login.get("error"):
        reason = login["error"]
    elif login.get("logged_in") and (not subscribed or not first_party):
        reason = "subscription_required"
    elif login.get("logged_in"):
        reason = "unsupported_version"
    else:
        reason = "authentication_required"
    return {"provider": "claude_code", "available": usable and block is None, "usable": usable,
            "plan": login.get("subscription"),
            "login": {key: login.get(key) for key in ("logged_in", "auth_method", "subscription", "cli_version",
                                                     "version_supported")},
            "blocked_until": block.get("blocked_until") if block else None,
            "resets_at": block.get("blocked_until") if block else None, "reason": reason,
            "last_rate_limit": (read_store().get("claude_code") or {}).get("last_rate_limit"),
            "checked_at": login.get("checked_at"), **({"extra_usage": True} if extra else {})}


def logged_in(provider, settings=None, *, clock=time.time) -> bool:
    """Whether a subscription's login works now, asked afresh and without a model call: Claude Code's ``auth status``
    and version (claude_quota), Codex's account read (codex_quota, which needs the runtime ``settings``). A spent quota
    still counts as logged in. The Studio resumes a run stopped for an expired login once this holds (D-155)."""
    if provider == "claude_code":
        return bool(claude_quota(refresh=True, clock=clock).get("usable"))
    if provider == "codex_cli" and settings is not None:
        return bool(codex_quota(settings, refresh=True, clock=clock).get("usable"))
    return False


def record_quota_failure(provider, error, *, settings=None, clock=time.time):
    """Codex: drop the cache and re-read. Claude: note the block until the reset the error named."""
    if provider == "codex_cli":
        return codex_quota(settings, refresh=True, clock=clock) if settings is not None else None
    if provider == "claude_code":
        details = getattr(error, "details", None) or {}
        until = parse_iso(details.get("blocked_until"))
        reason = details.get("reason")
        if until is None:
            until, reason = claude_block_window(str(error), now=datetime.fromtimestamp(clock(), timezone.utc))
        block = {"blocked_until": until.isoformat(), "reason": reason, "detected_at": iso_at(clock()),
                 "message_excerpt": clean_status(details.get("message_excerpt") or str(error), 160)}
        update_store("claude_code", {"block": block})
        return block
    return None


def quota_retry_at(error, *, clock=time.time, attempt=0) -> str:
    """When a paused run may be resumed automatically, always in the future.

    The reset the error named comes first. Else the store's reset of the provider that failed (``provider`` or
    ``earliest_provider`` in the details; both providers for an error that names none), else a wait that doubles
    with each automatic resume (``attempt``): 30 minutes, one hour, two hours. 2026-10-02: a Codex error without
    details took Claude's reset or a fixed half hour, and three resumes were spent within 90 minutes."""
    details = getattr(error, "details", None) or {}
    provider = details.get("provider") or details.get("earliest_provider")
    candidates = [details.get("blocked_until"), details.get("earliest_reset")]
    if provider in (None, "codex_cli"):
        candidates.append(((read_store().get("codex_cli") or {}).get("snapshot") or {}).get("resets_at"))
    if provider in (None, "claude_code"):
        candidates.append((claude_quota_state(clock=clock) or {}).get("blocked_until"))
    for value in candidates:
        parsed = parse_iso(value)
        if parsed and parsed.timestamp() > clock():
            return parsed.isoformat()
    steps = attempt if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt > 0 else 0
    return iso_at(clock() + RETRY_BACKOFF_SECONDS * 2 ** min(steps, 4))


def record_unavailable(provider, error, *, clock=time.time):
    """Note that a call found ``provider`` unusable (expired login, no subscription login, too old a CLI): the
    automatic rule passes it over for ``UNAVAILABLE_SECONDS`` and then checks it again; a completed Claude call
    clears the note. 2026-10-02: such a failure stopped auto runs although the other subscription had quota."""
    if provider not in {"codex_cli", "claude_code"}:
        return None
    note = {"reason": getattr(error, "code", None) or "unavailable", "detected_at": iso_at(clock()),
            "until": iso_at(clock() + UNAVAILABLE_SECONDS)}
    update_store(provider, {"unavailable": note})
    return note


def unavailable_state(provider, *, clock=time.time) -> dict | None:
    note = (read_store().get(provider) or {}).get("unavailable")
    if not isinstance(note, dict):
        return None
    until = parse_iso(note.get("until"))
    return note if until is not None and until.timestamp() > clock() else None


# The reasons of an unavailability note that a login check verifies itself (installed, logged in with the
# subscription); a CLI too old for one model (claude_version, codex_version) is not among them, the login check knows no model.
LOGIN_REASONS = frozenset({"authentication_required", "subscription_required", "claude_missing", "codex_missing",
                           "missing_executable"})


def with_unavailable(provider, snapshot, *, clock=time.time) -> dict:
    """The snapshot as the rule sees it: unusable while a call's note says so, naming that call's reason. A login
    check made after the note that finds the provider usable ends a note of a login reason: after ``claude auth
    login``, the check, the doctor and the next resume reported the provider unusable for up to ten minutes
    (2026-10-02 review)."""
    note = unavailable_state(provider, clock=clock)
    if note is None or not isinstance(snapshot, dict):
        return snapshot
    checked, detected = parse_iso(snapshot.get("checked_at")), parse_iso(note.get("detected_at"))
    if (snapshot.get("usable") and note.get("reason") in LOGIN_REASONS and checked is not None and detected is not None
            and checked > detected):
        return snapshot
    return {**snapshot, "available": False, "usable": False, "reason": note.get("reason") or "unavailable",
            "unavailable_until": note.get("until")}


def record_claude_success(rate_limit=None, *, clock=time.time, started_at=None):
    """A completed Claude call ends a block or unavailability note made before it started (``started_at``; any note
    without it) and keeps the CLI's latest window facts. A note made while it ran stays: on 2026-10-03 parallel calls
    ran into the weekly limit, one that had started before the block finished after it and cleared it, and the run
    paused until the other subscription's reset a week away instead of Claude's the next day."""
    values = {}
    if isinstance(rate_limit, dict):
        values["last_rate_limit"] = {"status": rate_limit.get("status"), "window": rate_limit.get("window"),
                                     "resets_at": rate_limit.get("resets_at"), "observed_at": iso_at(clock())}
    started = parse_iso(started_at)

    def noted_before(note):
        detected = parse_iso(note.get("detected_at")) if isinstance(note, dict) else None
        return isinstance(note, dict) and (started is None or detected is None or detected < started)
    # Nothing to note and nothing to clear: leave the store untouched (and uncreated).
    current = read_store().get("claude_code") or {}
    if not values and not any(noted_before(current.get(key)) for key in ("block", "unavailable")):
        return
    update_store("claude_code", values, remove=("block", "unavailable"), remove_if=noted_before)


def describe_snapshot(provider, snapshot) -> str:
    """One readable line per subscription for the CLI, doctor and Studio."""
    if provider == "codex_cli":
        plan = f" ({snapshot.get('plan')})" if snapshot.get("plan") else ""
        if not snapshot.get("usable"):
            return f"Codex-Abo{plan}: nicht nutzbar · {REASON_LABELS.get(snapshot.get('reason'), snapshot.get('reason') or 'unbekannt')}"
        parts = []
        for window in snapshot.get("windows") or []:
            label = WINDOW_LABELS.get(window.get("window_minutes"), f"{window.get('window_minutes')}-Minuten-Fenster")
            used = window.get("used_percent")
            reset = local_text(window.get("resets_at"))
            usage = f"{label} {used:g} % verbraucht" if isinstance(used, (int, float)) else f"{label} ohne Angabe"
            parts.append(usage + (f" (Reset {reset})" if reset else ""))
        state = "bereit" if snapshot.get("available") else "kein Kontingent · " + REASON_LABELS.get(
            snapshot.get("reason"), snapshot.get("reason") or "Limit")
        return f"Codex-Abo{plan}: " + (" · ".join(parts) + " · " if parts else "") + state
    login = snapshot.get("login") or {}
    plan = f" ({snapshot.get('plan')})" if snapshot.get("plan") else ""
    version = f" · Claude Code {login.get('cli_version')}" if login.get("cli_version") else ""
    if not snapshot.get("usable"):
        return f"Claude-Abo{plan}: nicht nutzbar · {REASON_LABELS.get(snapshot.get('reason'), snapshot.get('reason') or 'unbekannt')}{version}"
    if snapshot.get("available"):
        return f"Claude-Abo{plan}: angemeldet über claude.ai{version} · bereit" + (
            " · Zusatzkontingent: Sperren werden übergangen" if snapshot.get("extra_usage") else "")
    until = local_text(snapshot.get("blocked_until"))
    return (f"Claude-Abo{plan}: angemeldet über claude.ai{version} · Sperre bis {until} "
            f"({REASON_LABELS.get(snapshot.get('reason'), snapshot.get('reason') or 'Limit')})")


def choose_subscription(settings, candidates: dict, *, prefer="codex_cli", exclude=(), refresh=False,
                        refused=None, unfit=(), clock=time.time) -> dict:
    """The preferred subscription while it is available, else the other one, else pause naming the earliest reset.

    ``refused`` maps a provider this call was just refused by to the reset its error named. With extra usage on, the
    store's block is passed over and Claude's snapshot reads as ready, so that reset was lost and the run waited for
    Codex's, days later (review 2026-12-23). ``unfit`` names providers this call's prompt does not fit: their reset
    changes nothing for it."""
    order = [prefer] + [provider for provider in candidates if provider != prefer]
    snapshots = {}

    def passed_over(name):
        # A provider this call left out although it had quota: it failed this call or cannot take its prompt.
        if name in exclude and snapshots[name].get("available"):
            return "excluded"
        if snapshots[name].get("usable"):
            return "exhausted_until " + str(snapshots[name].get("resets_at"))
        return "unavailable (" + str(snapshots[name].get("reason")) + ")"
    for provider in order:
        if provider not in candidates:
            continue
        # A provider noted unusable for a login reason is checked afresh: a login since then ends the note at once.
        note = unavailable_state(provider, clock=clock)
        fresh = refresh or (note is not None and note.get("reason") in LOGIN_REASONS)
        snapshot = codex_quota(settings, refresh=fresh, clock=clock) if provider == "codex_cli" else \
            claude_quota(refresh=fresh, clock=clock)
        snapshot = with_unavailable(provider, snapshot, clock=clock)
        until = parse_iso((refused or {}).get(provider))
        if until is not None and until.timestamp() > clock() and snapshot.get("available"):
            snapshot = {**snapshot, "available": False, "blocked_until": until.isoformat(),
                        "resets_at": until.isoformat(), "reason": "unclear_limit"}
        snapshots[provider] = snapshot
        if provider in exclude or not snapshot.get("available"):
            continue
        reasons =[f"{name.split('_')[0]}_{passed_over(name)}" for name in order if name in snapshots and name != provider]
        reasons.append(f"{provider.split('_')[0]}_available")
        return {"provider": provider, **candidates[provider], "mode": "auto", "reason": "; ".join(reasons),
                "snapshots": snapshots, "decided_at": iso_at(clock())}
    if not any(snapshot.get("usable") for snapshot in snapshots.values()):
        raise AppError("Kein Abo-Anbieter ist nutzbar: Codex CLI und Claude Code sind nicht installiert oder nicht "
                       "per Abo angemeldet (codex login / claude auth login). " +
                       " ".join(describe_snapshot(name, snapshots[name]) + "." for name in order if name in snapshots),
                       code="subscription_required", status="blocked", details={"snapshots": snapshots})
    resets = sorted((parse_iso(snapshot.get("resets_at")), name) for name, snapshot in snapshots.items()
                    if snapshot.get("usable") and name not in unfit and parse_iso(snapshot.get("resets_at")))
    earliest = resets[0] if resets else None
    message = "Kein Abo hat gerade Kontingent. " + " ".join(
        describe_snapshot(name, snapshots[name]) + "." for name in order if name in snapshots)
    if earliest:
        message += (f" Frühester Reset: {format_local(earliest[0])} "
                    f"({'Codex' if earliest[1] == 'codex_cli' else 'Claude'}).")
    message += " Später mit 'pla resume' fortsetzen."
    raise AppError(message, code="subscriptions_exhausted", status="waiting_for_quota",
                   details={"earliest_reset": earliest[0].isoformat() if earliest else None,
                            "earliest_provider": earliest[1] if earliest else None, "snapshots": snapshots})


def quota_overview(settings, *, refresh=True, clock=time.time) -> dict:
    """Both subscriptions at a glance, for ``pla quota``, the doctor and the Studio check."""
    codex = with_unavailable("codex_cli", codex_quota(settings, refresh=refresh, clock=clock), clock=clock)
    claude = with_unavailable("claude_code", claude_quota(refresh=refresh, clock=clock), clock=clock)
    return {"checked_at": iso_at(clock()), "codex_cli": codex, "claude_code": claude,
            "lines": [describe_snapshot("codex_cli", codex), describe_snapshot("claude_code", claude)],
            "any_usable": bool(codex.get("usable") or claude.get("usable")),
            "any_available": bool(codex.get("available") or claude.get("available"))}
