import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from podcast_automate import claude_code
from podcast_automate.claude_code import (ClaudeCodeAdapter, claude_block_window, claude_command,
                                          classify_claude_failure)
from podcast_automate.errors import AppError
from podcast_automate.model_trace import trace_view
from podcast_automate.models import Contract, RuntimeSettings, TextProbeOutput


class Result(Contract):
    reason: str


# A stand-in for the Claude Code CLI 2.1.92 envelope observed on 2026-09-19 (docs/specs/2026-09-19-claude-backend-plan.md, Phase 0).
FAKE_CLAUDE = r'''
import json, os, sys, time
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
mode = os.environ.get("PLA_CLAUDE_TEST", "ok")
# "apikey" and "apikey_<mode>": a claude_api call, which gets the key and nothing that could outrank or redirect it.
api = mode.startswith("apikey")
if api:
    mode = mode[len("apikey_"):] if mode != "apikey" else "ok"
key_call = api and sys.argv[1:2] == ["-p"]
if key_call:
    assert os.environ.get("ANTHROPIC_API_KEY") == "sk-ant-test-key-0123456789"
    assert not any(k in os.environ for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                                             "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "OPENROUTER_API_KEY"))
else:
    assert not any(k in os.environ for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "OPENROUTER_API_KEY"))
assert os.environ.get("DISABLE_TELEMETRY") == "1" and os.environ.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC") == "1"
assert os.environ.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS") == "64000"
# No call loads or writes the user's own Claude Code notes, and none runs at a level its receipt does not name.
assert os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY") == "1" and "CLAUDE_CODE_EFFORT_LEVEL" not in os.environ
args = sys.argv[1:]
if args == ["auth", "status", "--json"]:
    assert not api, "a call on the key never asks for the login"
    print(json.dumps({"loggedIn": mode != "logout", "authMethod": "apiKey" if mode == "api" else
                      "oauth_token" if mode == "token" else "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max", "email": "private@example.org"}))
    sys.exit(0)
if args == ["--version"]:
    # 2.1.92 is the last CLI before Opus 5.5 and xhigh; it must count as too old.
    print("2.1.92 (Claude Code)" if mode == "old" else "2.1.283 (Claude Code)")
    sys.exit(0)
def value(flag):
    return args[args.index(flag) + 1]
assert args[0] == "-p" and value("--output-format") == "stream-json" and "--verbose" in args
assert "--include-partial-messages" in args and "--no-session-persistence" in args
assert value("--permission-mode") == "dontAsk" and value("--setting-sources") == "" and "--strict-mcp-config" in args
assert "--disable-slash-commands" in args and value("--system-prompt") and float(value("--max-budget-usd")) > 0
assert value("--model") == "claude-opus-5" and value("--effort") == "high"
schema = json.loads(value("--json-schema"))
assert schema["additionalProperties"] is False and "default" not in json.dumps(schema)
search = value("--tools") == "WebSearch,WebFetch"
assert search or value("--tools") == ""
if search:
    assert value("--allowedTools") == "WebSearch,WebFetch"
prompt = sys.stdin.read()
try:
    payload = json.loads(prompt.splitlines()[-1])
except ValueError:
    payload = {}
def emit(event):
    print(json.dumps(event), flush=True)
def delta(index, kind, **fields):
    emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": index, "delta": {"type": kind, **fields}}})
if mode == "refused":
    print("error: unknown option", file=sys.stderr)
    sys.exit(1)
emit({"type": "system", "subtype": "init", "model": "claude-opus-5", "session_id": "s", "tools": [],
      **({"apiKeySource": "none" if mode == "keyless" else "ANTHROPIC_API_KEY"} if api else {})})
if mode == "hang":
    time.sleep(20)
if mode == "died":
    # Killed by the system while it answered: model work, and no result line that would name its cost.
    emit({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "m1"}}})
    sys.exit(137)
if mode == "budget":
    emit({"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "num_turns": 1, "total_cost_usd": 12.04,
          "errors": ["Reached maximum budget ($0.001) test-only-secret"], "usage": {}})
    sys.exit(1)
if mode == "credits":
    emit({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "Credit balance is too low"}]},
          "error": "billing_error"})
    emit({"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "result": "Credit balance is too low",
          "usage": {}})
    sys.exit(1)
emit({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "m1"}}})
delta(0, "thinking_delta", thinking="")
delta(1, "input_json_delta", partial_json='{"reason": "Alpha')
time.sleep(.05)
delta(1, "input_json_delta", partial_json=' Beta"}')
if mode == "truncated":
    # An answer cut at the output cap, as CLI 2.1.92 reports it (observed 2026-09-20 on a dossier call).
    cut = ("API Error: Claude's response exceeded the 32000 output token maximum. To configure this behavior, "
           "set the CLAUDE_CODE_MAX_OUTPUT_TOKENS environment variable. test-only-secret")
    emit({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": cut}]}, "error": "max_output_tokens"})
    emit({"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "stop_reason": "max_tokens",
          "result": cut, "usage": {}})
    sys.exit(1)
if mode == "retry":
    emit({"type": "system", "subtype": "api_retry", "attempt": 1, "error": "rate_limit"})
structured = {"topic": "incomplete"} if mode == "invalid" else (
    {"topic": payload.get("topic", ""), "focus_questions": ["Wie und warum?"], "note": "Keine Quellenrecherche."}
    if "topic" in payload else {"reason": "Alpha Beta"})
if mode == "surrogate":
    # Half of an emoji: json.dumps writes it as the escape \ud83d, which decodes to a lone surrogate.
    structured = {"reason": "Alpha \ud83d Beta"}
emit({"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t1", "name": "StructuredOutput", "input": structured}]}})
if search and mode == "fetchonly":
    emit({"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t4", "name": "WebFetch", "input": {"url": "https://example.org/known", "prompt": "read"}}]}})
if search and mode not in {"nosearch", "fetchonly"}:
    emit({"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t2", "name": "WebSearch", "input": {"query": "actual query"}}]}})
    emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "content": "results"}]}})
    emit({"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t3", "name": "WebFetch", "input": {"url": "https://example.org/paper", "prompt": "read"}}]}})
resets = int(time.time()) + 3600
# A seven-day window that runs low reports "allowed_warning" on every call that still goes through (2026-10-02).
warned = mode in {"warning", "warning_retries"}
emit({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected" if mode == "quota" else
      "allowed_warning" if warned else "allowed", "resetsAt": resets, "rateLimitType": "seven_day" if warned else "five_hour",
      **({"isUsingOverage": False, "overageStatus": "rejected"} if mode == "warning" else {})}})
if mode == "warning_retries":
    print("(node:14290) Warning: a deprecated API is used", file=sys.stderr)
    emit({"type": "result", "subtype": "error_max_structured_output_retries", "is_error": True, "num_turns": 6,
          "errors": ["Failed to provide valid structured output after 5 attempts"], "usage": {}})
    sys.exit(1)
emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "Structured output provided successfully"}]}})
if mode == "quota":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "num_turns": 2,
          "result": "You've hit your Opus limit test-only-secret", "errors": [], "usage": {}})
    sys.exit(1)
if mode == "quota_text":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "num_turns": 2,
          "result": "You've hit your weekly limit test-only-secret", "errors": [], "usage": {}})
    sys.exit(1)
if mode == "incomplete":
    sys.exit(0)
final = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "stop_reason": "end_turn",
         "total_cost_usd": 0.0087, "session_id": "s",
         "usage": {"input_tokens": 4, "output_tokens": 123, "cache_read_input_tokens": 691, "cache_creation_input_tokens": 849,
                   "server_tool_use": {"web_search_requests": 1 if search and mode not in {"nosearch", "fetchonly"} else 0}},
         "modelUsage": {"claude-opus-5": {"costUSD": 0.0087, "contextWindow": 200000, "maxOutputTokens": 32000}},
         "structured_output": structured}
if mode == "missing":
    del final["structured_output"]
if mode == "leak":
    final["result"] = os.environ["ANTHROPIC_API_KEY"]
if mode == "nel":
    # JSON leaves U+0085 unescaped inside a text; str.splitlines cuts there.
    final["structured_output"] = {"reason": "Alpha\u0085Beta"}
    print(json.dumps(final, ensure_ascii=False), flush=True)
    sys.exit(0)
emit(final)
'''


def setUpModule():
    # The quota store in a folder that goes with the module, never ~/.podcast-automate.
    folder = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(folder.cleanup)
    store_env = patch.dict(os.environ, {"PLA_SUBSCRIPTIONS_STORE": str(Path(folder.name) / "subscriptions.json")})
    store_env.start()
    unittest.addModuleCleanup(store_env.stop)


def fake_cli(root):
    script = root / "claude fake.py"
    script.write_text(FAKE_CLAUDE, encoding="utf-8")
    return [sys.executable, str(script)]


class ClaudeApiAdapterTests(unittest.TestCase):
    """The Claude Code CLI on the user's own Anthropic key, the billed provider claude_api (D-145)."""

    KEY = "sk-ant-test-key-0123456789"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.adapter = ClaudeCodeAdapter(RuntimeSettings(text_timeout_seconds=4), model="claude-opus-5",
                                         reasoning_effort="high", auth="api_key", api_key=self.KEY)
        mock = patch.object(self.adapter, "command", return_value=fake_cli(self.root))
        mock.start()
        self.addCleanup(mock.stop)

    def call(self, mode, directory=None, prompt="Synthetic test only"):
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": mode, "ANTHROPIC_AUTH_TOKEN": "outranking-token",
                                     "ANTHROPIC_BASE_URL": "https://elsewhere.example", "CLAUDE_CODE_USE_BEDROCK": "1"}):
            return self.adapter.structured(prompt, Result, self.root / (directory or mode), prompt_version="test")

    def assert_no_key(self, directory):
        for path in directory.rglob("*"):
            if path.is_file():
                self.assertNotIn(self.KEY.encode(), path.read_bytes(), path.name)

    def test_a_call_on_the_key_uses_only_the_key_and_records_what_it_bills(self):
        result, metadata = self.call("apikey")
        self.assertEqual(result.reason, "Alpha Beta")
        self.assertEqual((metadata["provider"], metadata["auth_mode"], metadata["adapter_version"]),
                         ("claude_api", "api_key", "claude_api.v1"))
        self.assertEqual((metadata["reported_cost_usd"], metadata["separately_billed_cost"], metadata["cost_currency"]),
                         (0.0087, 0.0087, "USD"))
        self.assertEqual(metadata["api_key_source"], "ANTHROPIC_API_KEY")
        self.assertNotIn("Gegenwert", metadata["cost_basis"])
        self.assert_no_key(self.root / "apikey")

    def test_failures_on_the_key_keep_their_cost_and_name_the_billed_cause(self):
        expectations = {"apikey_invalid": ("rejected_output", "blocked", 0.0087),
                        "apikey_budget": ("claude_budget_cap", "blocked", 12.04),
                        "apikey_quota": ("anthropic_rate_limit", "waiting_for_quota", None),
                        "apikey_credits": ("anthropic_credits", "waiting_for_quota", None),
                        "apikey_keyless": ("claude_api_auth_mismatch", "blocked", None)}
        for mode, (code, status, billed) in expectations.items():
            with self.subTest(mode=mode), self.assertRaises(AppError) as error:
                self.call(mode)
            self.assertEqual((error.exception.code, error.exception.status), (code, status))
            self.assertEqual(error.exception.details.get("billed_usd"), billed)
            receipt = json.loads((self.root / mode / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt.get("billed_usd"), billed)
            self.assertFalse((self.root / mode / "response.json").exists())
            self.assert_no_key(self.root / mode)

    def test_an_ending_without_a_readable_cost_counts_at_the_estimate_never_as_free(self):
        """Review 2026-12-23: a CLI that died while it answered, and an answer dropped for the key in it, were booked at
        0 USD, although the first had run model work and the second named its cost."""
        from podcast_automate.provider_pool import ended_row
        for mode, code, state, usd in (("apikey_died", "claude_failed", "unpriced", None),
                                       ("apikey_leak", "credential_in_response", "priced", 0.0087),
                                       ("apikey_refused", "claude_failed", "free", None)):
            # "refused" ends on the CLI's own arguments, before it says that it started.
            with self.subTest(mode=mode):
                with self.assertRaises(AppError) as error:
                    self.call(mode)
                row = ended_row({}, error=error.exception)
                self.assertEqual((error.exception.code, row["state"], row["usd"]), (code, state, usd))
                receipt = json.loads((self.root / mode / "failure.json").read_text(encoding="utf-8"))
                self.assertEqual(receipt.get("billed_unknown"), True if state == "unpriced" else None)
                self.assert_no_key(self.root / mode)

    def test_a_call_is_capped_at_the_money_its_run_has_left(self):
        """Review 2026-12-23: every call might cost 12 USD, whatever the run's money limit had left. A call that uses up
        the rest stops the run at its limit, which a raise lets go on, not as a call that is too large."""
        self.adapter.limit_to(None)
        self.adapter.limit_to(20.0)
        self.assertEqual((self.adapter.max_budget_usd, self.adapter.money_limited), (12.0, False))
        self.adapter.limit_to(1.234)
        args = self.adapter.arguments("{}", search=False)
        self.assertEqual(args[args.index("--max-budget-usd") + 1], "1.23")
        with self.assertRaises(AppError) as error:
            self.call("apikey_budget")
        self.assertEqual((error.exception.code, error.exception.status, error.exception.details["billed_usd"]),
                         ("cost_limit_reached", "blocked", 12.04))
        # A sum the parallel calls have just used up still names an amount the CLI accepts.
        self.adapter.limit_to(-0.5)
        self.assertEqual(self.adapter.max_budget_usd, 0.01)

    def test_without_a_key_or_with_the_key_in_the_prompt_no_cli_starts(self):
        keyless = ClaudeCodeAdapter(RuntimeSettings(text_timeout_seconds=4), model="claude-opus-5", auth="api_key")
        with patch.dict(os.environ, {}, clear=False), patch("podcast_automate.claude_code.run_process") as process:
            os.environ.pop("ANTHROPIC_API_KEY", None)
            with self.assertRaises(AppError) as missing:
                keyless.structured("Synthetic test only", Result, self.root / "keyless", prompt_version="test")
            with self.assertRaises(AppError) as leaked:
                self.adapter.structured("key " + self.KEY, Result, self.root / "leaked", prompt_version="test")
        self.assertEqual((missing.exception.code, missing.exception.status), ("anthropic_key_required", "blocked"))
        self.assertEqual(leaked.exception.code, "credential_in_prompt")
        process.assert_not_called()

    def test_the_same_causes_keep_their_subscription_codes_without_the_key(self):
        """The API-key mode must not change how a subscription failure is read (2026-10-02 rule)."""
        self.assertEqual(classify_claude_failure("You've hit your weekly limit").code, "claude_quota_exhausted")
        self.assertEqual(classify_claude_failure("You've hit your weekly limit", auth="api_key").code,
                         "anthropic_rate_limit")
        self.assertEqual(classify_claude_failure("x", api_error="billing_error").code, "claude_failed")
        self.assertEqual(classify_claude_failure("x", api_error="billing_error", auth="api_key").code,
                         "anthropic_credits")
        self.assertEqual(classify_claude_failure("x", api_error="authentication_failed", auth="api_key").code,
                         "anthropic_authentication")


class ClaudeCodeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "Spaces & Umlaut ä"
        self.root.mkdir()
        self.adapter = ClaudeCodeAdapter(RuntimeSettings(text_timeout_seconds=4), model="claude-opus-5", reasoning_effort="high")
        mock = patch.object(self.adapter, "command", return_value=fake_cli(self.root))
        mock.start()
        self.addCleanup(mock.stop)

    def call(self, directory="call", **kwargs):
        return self.adapter.structured("Synthetic test only", Result, self.root / directory, prompt_version="test", **kwargs)

    def test_subscription_call_streams_structured_output_and_scrubs_api_keys(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-only", "ANTHROPIC_AUTH_TOKEN": "test-only",
                                     "OPENAI_API_KEY": "test-only", "CLAUDE_CODE_EFFORT_LEVEL": "max"}):
            result, metadata = self.call()
        self.assertEqual(result.reason, "Alpha Beta")
        self.assertEqual(metadata["provider"], "claude_code")
        self.assertEqual(metadata["auth_mode"], "claude.ai")
        self.assertEqual(metadata["adapter_version"], "claude_code.v1")
        self.assertEqual(metadata["cli_version"], "2.1.283")
        self.assertEqual(metadata["requested_model"], "claude-opus-5")
        self.assertEqual(metadata["actual_model"], "claude-opus-5")
        self.assertEqual(metadata["requested_reasoning_effort"], "high")
        self.assertEqual(metadata["usage"]["input_tokens"], 4)
        self.assertEqual(metadata["usage"]["cache_read_input_tokens"], 691)
        self.assertEqual(metadata["reported_cost_usd"], 0.0087)
        self.assertIn("Gegenwert", metadata["cost_basis"])
        self.assertIsNone(metadata["separately_billed_cost"])
        self.assertEqual(metadata["num_turns"], 2)
        self.assertFalse(metadata["research_performed"])
        self.assertEqual(metadata["rate_limit"]["status"], "allowed")
        self.assertEqual(metadata["rate_limit"]["window"], "five_hour")
        saved = json.loads((self.root / "call/metadata.json").read_text(encoding="utf-8"))
        self.assertNotIn("session_id", saved)
        self.assertEqual(json.loads((self.root / "call/response.json").read_text(encoding="utf-8")), {"reason": "Alpha Beta"})
        self.assertEqual(json.loads((self.root / "call/search_events.json").read_text(encoding="utf-8")), [])
        trace = trace_view(self.root / "call")
        self.assertIn("Einordnung: Alpha Beta", str(trace))
        diagnostics = json.loads((self.root / "call/diagnostics.json").read_text(encoding="utf-8"))
        self.assertEqual(diagnostics["stream_deltas"], 2)
        self.assertIn("first_content_at", diagnostics)
        self.assertEqual(diagnostics["status"], "completed")
        activity = (self.root / "call/activity.json").read_text(encoding="utf-8")
        self.assertIn("Strukturierte Antwort empfangen", activity)

    def test_half_an_emoji_in_the_answer_is_replaced_instead_of_crashing_after_the_call(self):
        """Review 2026-11-14: a lone surrogate (\\ud83d) in the CLI's JSON passed validation, then writing response.json
        raised UnicodeEncodeError after the answer had been received, and the stage stopped as invalid_local_data."""
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "surrogate"}):
            result, _ = self.call("surrogate")
        self.assertEqual(result.reason, "Alpha � Beta")
        self.assertEqual(json.loads((self.root / "surrogate/response.json").read_text(encoding="utf-8")),
                         {"reason": "Alpha � Beta"})

    def test_a_line_separator_inside_an_answer_does_not_cut_its_event(self):
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "nel"}):
            result, _ = self.call("nel")
        self.assertEqual(result.reason, "Alpha\u0085Beta")

    def test_the_subscriptions_own_token_counts_as_its_login_and_another_bearer_token_does_not(self):
        """Review 2026-12-23: CLAUDE_CODE_OAUTH_TOKEN was kept for subscription calls (D-236), but the CLI reports it as
        "oauth_token", and every call stopped as subscription_required."""
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "token", "CLAUDE_CODE_OAUTH_TOKEN": "test-only"}):
            self.assertEqual(self.call("token")[0].reason, "Alpha Beta")
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "token"}):
            os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
            with self.assertRaises(AppError) as error:
                self.call("other")
        self.assertEqual(error.exception.code, "subscription_required")

    def test_sonnet_5_5_needs_the_cli_that_lists_it(self):
        # CLI 2.1.283 has no catalog entry for Sonnet 5.5; 2.1.284 has (2026-09-29). Opus keeps working with 2.1.283.
        sonnet = ClaudeCodeAdapter(RuntimeSettings(text_timeout_seconds=4), model="claude-sonnet-5-5", reasoning_effort="high")
        with patch.object(sonnet, "command", return_value=fake_cli(self.root)), self.assertRaises(AppError) as error:
            sonnet.cli_version()
        self.assertEqual((error.exception.code, error.exception.status), ("claude_version", "blocked"))
        self.assertIn("2.1.284", str(error.exception))
        self.assertIn("claude update", str(error.exception))
        self.assertEqual(self.adapter.cli_version(), "2.1.283")

    def test_haiku_5_5_needs_the_cli_that_lists_it(self):
        # CLI 2.1.289 and 2.1.292 have no catalog entry for Haiku 5.5; 2.1.293 has (2026-10-07).
        for reported, refused in (("2.1.292", True), ("2.1.293", False)):
            haiku = ClaudeCodeAdapter(RuntimeSettings(text_timeout_seconds=4), model="claude-haiku-5-5",
                                      reasoning_effort="xhigh")
            answer = type("Result", (), {"returncode": 0, "stdout": f"{reported} (Claude Code)\n"})()
            with self.subTest(cli=reported), patch.object(haiku, "command", return_value=fake_cli(self.root)), \
                    patch("podcast_automate.claude_code.run_process", return_value=answer):
                if refused:
                    with self.assertRaises(AppError) as error:
                        haiku.cli_version()
                    self.assertEqual(error.exception.code, "claude_version")
                    self.assertIn("2.1.293", str(error.exception))
                else:
                    self.assertEqual(haiku.cli_version(), "2.1.293")

    def test_opus_5_6_and_sonnet_5_6_need_the_cli_that_brought_them(self):
        # Claude Code's changelog names 2.1.354 for both (2026-12-24, D-291).
        from podcast_automate.claude_code import parse_version, require_cli
        for model in ("claude-opus-5-6", "claude-sonnet-5-6"):
            with self.subTest(model=model):
                with self.assertRaises(AppError) as error:
                    require_cli(parse_version("2.1.353 (Claude Code)"), model)
                self.assertEqual((error.exception.code, error.exception.status), ("claude_version", "blocked"))
                self.assertIn("2.1.354", str(error.exception))
                require_cli(parse_version("2.1.354 (Claude Code)"), model)

    def test_the_output_cap_is_the_one_the_cli_lists_for_the_model(self):
        # CLI 2.1.286 lists Opus 5.5 and Sonnet 5.5 with 128 000 output tokens; a blanket 64 000 cut the Transformer
        # outline of 2026-10-02. CLI 2.1.293 lists Haiku 5.5 with the same, and Anthropic's model list gives it to the
        # 5.6 models. Other model ids keep 64 000, which the fake CLI asserts for claude-opus-5.
        self.assertEqual({model: claude_code.claude_environment(model)["CLAUDE_CODE_MAX_OUTPUT_TOKENS"]
                          for model in ("claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6", "claude-sonnet-5-5",
                                        "claude-opus-5-5", "claude-opus-5", None)},
                         {"claude-haiku-5-5": "128000", "claude-sonnet-5-6": "128000", "claude-opus-5-6": "128000",
                          "claude-sonnet-5-5": "128000", "claude-opus-5-5": "128000",
                          "claude-opus-5": "64000", None: "64000"})
        sonnet = ClaudeCodeAdapter(RuntimeSettings(text_timeout_seconds=4), model="claude-sonnet-5-5", reasoning_effort="high")
        caps = []

        def process(args, **kwargs):
            caps.append(kwargs["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"])
            raise AppError("Stopped by the test before any CLI starts.", code="claude_failed")
        # command() too: CI installs no Claude CLI, and its lookup would fail before run_process.
        with patch.object(sonnet, "check_login"), patch.object(sonnet, "cli_version", return_value="2.1.286"), \
                patch.object(sonnet, "command", return_value=fake_cli(self.root)), \
                patch("podcast_automate.claude_code.run_process", side_effect=process), self.assertRaises(AppError):
            sonnet.structured("Synthetic test only", Result, self.root / "sonnet", prompt_version="test")
        self.assertEqual(caps, ["128000"])

    def test_failures_are_classified_and_receipts_carry_no_provider_text(self):
        expectations = {"quota": ("claude_quota_exhausted", "waiting_for_quota"),
                        "quota_text": ("claude_quota_exhausted", "waiting_for_quota"),
                        "budget": ("claude_budget_cap", "blocked"), "invalid": ("rejected_output", "blocked"),
                        "missing": ("invalid_model_output", "failed"),
                        "logout": ("authentication_required", "blocked"), "api": ("subscription_required", "blocked"),
                        "old": ("claude_version", "blocked"), "incomplete": ("claude_failed", "failed"),
                        "truncated": ("claude_output_limit", "blocked")}
        for mode, (code, status) in expectations.items():
            with self.subTest(mode=mode), patch.dict(os.environ, {"PLA_CLAUDE_TEST": mode}):
                self.adapter._version = None
                with self.assertRaises(AppError) as error:
                    self.call(mode)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(error.exception.status, status)
                self.assertFalse((self.root / mode / "response.json").exists())
                for name in ("failure.json", "diagnostics.json", "activity.json", "model_trace.json"):
                    path = self.root / mode / name
                    if path.exists():
                        self.assertNotIn("test-only-secret", path.read_text(encoding="utf-8"))
        # An answer cut at the output cap names the cap, never the connection, and keeps the CLI's category.
        cut = json.loads((self.root / "truncated/failure.json").read_text(encoding="utf-8"))
        self.assertEqual((cut["result_subtype"], cut["exit_code"], cut["api_error"], cut["reason"], cut["output_limit_tokens"]),
                         ("success", 1, "max_output_tokens", "output_tokens", 32000))
        self.assertIn("Ausgabelimit", (self.root / "truncated/activity.json").read_text(encoding="utf-8"))
        self.assertIn("output_limit", json.loads((self.root / "truncated/diagnostics.json").read_text(encoding="utf-8"))["categories"])
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "truncated"}), self.assertRaises(AppError) as error:
            self.call("truncated_details")
        self.assertIn("32000 Tokens", str(error.exception))
        self.assertNotIn("Verbindung", str(error.exception))
        # A parsed answer the contract rejects is charged, kept and correctable; a missing one is not an answer.
        receipt = json.loads((self.root / "invalid/failure.json").read_text(encoding="utf-8"))
        self.assertEqual((receipt["code"], receipt["result_subtype"], receipt["exit_code"]), ("rejected_output", "success", 0))
        self.assertTrue(receipt["validation_errors"])
        self.assertTrue(all(set(item) == {"loc", "msg", "type"} for item in receipt["validation_errors"]))
        self.assertEqual(json.loads((self.root / "invalid/rejected_output.json").read_text(encoding="utf-8")),
                         {"topic": "incomplete"})
        self.assertEqual(json.loads((self.root / "invalid/activity.json").read_text(encoding="utf-8"))["status"], "rejected_output")
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "invalid"}), self.assertRaises(AppError) as error:
            self.call("invalid_details")
        self.assertEqual(error.exception.details["payload"], {"topic": "incomplete"})
        self.assertEqual(error.exception.details["defects"], receipt["validation_errors"])
        self.assertIn("reason", str(error.exception))
        missing = json.loads((self.root / "missing/failure.json").read_text(encoding="utf-8"))
        self.assertEqual((missing["code"], missing["result_subtype"]), ("invalid_model_output", "success"))
        self.assertFalse((self.root / "missing/rejected_output.json").exists())
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "quota"}), self.assertRaises(AppError) as error:
            self.call("quota_details")
        until = datetime.fromisoformat(error.exception.details["blocked_until"])
        self.assertLess(abs((until - datetime.now(timezone.utc)) - timedelta(hours=1)), timedelta(minutes=5))
        self.assertEqual(error.exception.details["reason"], "five_hour")
        self.assertIn("wieder verfügbar ab", str(error.exception))
        receipt = json.loads((self.root / "quota_details/failure.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["blocked_until"], error.exception.details["blocked_until"])
        self.assertEqual(receipt["result_subtype"], "error_during_execution")
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "quota_text"}), self.assertRaises(AppError) as error:
            self.call("quota_weekly")
        monday = datetime.fromisoformat(error.exception.details["blocked_until"])
        self.assertEqual(monday.weekday(), 0)
        self.assertEqual(error.exception.details["reason"], "weekly_limit")

    def test_a_window_warning_is_no_block_and_a_failure_under_it_keeps_its_own_class(self):
        """2026-10-02: Claude's weekly window reported "allowed_warning" on every call, and each failing call became
        claude_quota_exhausted until the reset; the shared store then kept auto runs of all projects off Claude."""
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "warning_retries"}), self.assertRaises(AppError) as error:
            self.call("warning_retries")
        self.assertEqual((error.exception.code, error.exception.status), ("claude_structured_output", "failed"))
        self.assertNotIn("blocked_until", json.loads((self.root / "warning_retries/failure.json").read_text(encoding="utf-8")))
        diagnostics = json.loads((self.root / "warning_retries/diagnostics.json").read_text(encoding="utf-8"))
        self.assertNotIn("quota", diagnostics.get("categories", {}))
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "warning"}):
            _, metadata = self.call("warning")
        # The warning stays visible as the call's window facts, and the extra-usage fields where the CLI names them.
        self.assertEqual((metadata["rate_limit"]["status"], metadata["rate_limit"]["window"]), ("allowed_warning", "seven_day"))
        self.assertEqual((metadata["rate_limit"]["using_overage"], metadata["rate_limit"]["overage_status"]), (False, "rejected"))
        _, plain = self.call("plain")
        self.assertEqual(set(plain["rate_limit"]), {"status", "window", "resets_at"})

    def test_the_schema_is_measured_as_windows_receives_it(self):
        # Every '"' of the schema travels as '\"': a schema whose raw text fits can exceed the line once escaped.
        schema = json.dumps(claude_code.strict_schema(Result), separators=(",", ":"), ensure_ascii=True)
        with patch.object(claude_code, "MAX_SCHEMA_CHARS", len(schema) + 1), self.assertRaises(AppError) as error:
            self.call("escaped")
        self.assertEqual(error.exception.code, "invalid_output_schema")
        with patch.object(claude_code, "MAX_COMMAND_LINE_CHARS", 100), self.assertRaises(AppError) as error:
            self.call("long_line")
        self.assertEqual(error.exception.code, "invalid_output_schema")
        self.assertFalse((self.root / "long_line/diagnostics.json").exists())
        self.assertEqual(self.call("fits")[0].reason, "Alpha Beta")

    def test_research_requires_observed_search_tool_events(self):
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "nosearch"}), self.assertRaises(AppError) as error:
            self.call("nosearch", search=True)
        self.assertEqual(error.exception.code, "search_not_observed")
        # The model worked: without the receipt a resume took the call for one that never ran and gave it back.
        receipt = json.loads((self.root / "nosearch/failure.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["code"], "search_not_observed")
        # Opening a known page without a query is browsing as well; it counts, but not as a search request.
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "fetchonly"}):
            _, fetched = self.call("fetchonly", search=True)
        self.assertTrue(fetched["research_performed"])
        self.assertEqual((fetched["web_search_events"], fetched["web_search_requests"]), (1, 0))
        self.assertEqual(fetched["observed_search_queries"], [])
        _, metadata = self.call("search", search=True)
        self.assertTrue(metadata["research_performed"])
        self.assertEqual(metadata["web_search_events"], 2)
        self.assertEqual(metadata["web_search_requests"], 1)
        self.assertEqual(metadata["observed_search_queries"], ["actual query"])
        events = json.loads((self.root / "search/search_events.json").read_text(encoding="utf-8"))
        self.assertEqual(events[0]["action"], {"type": "search", "query": "actual query"})
        self.assertEqual(events[1]["action"]["type"], "open_page")
        activity = (self.root / "search/activity.json").read_text(encoding="utf-8")
        self.assertIn("Websuche gestartet: actual query", activity)
        self.assertIn("Websuche abgeschlossen", activity)
        self.assertIn("example.org", activity)

    def test_retry_notice_is_categorized_and_does_not_invalidate_success(self):
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "retry"}):
            result, _ = self.call("retry")
        self.assertEqual(result.reason, "Alpha Beta")
        diagnostics = json.loads((self.root / "retry/diagnostics.json").read_text(encoding="utf-8"))
        self.assertEqual(diagnostics["categories"]["retry"], 1)

    def test_timeout_and_cancel_stop_the_owned_process(self):
        self.adapter.settings = self.adapter.settings.model_copy(update={"text_timeout_seconds": 1})
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "hang"}), self.assertRaises(AppError) as error:
            self.call("hang")
        self.assertEqual(error.exception.code, "timeout")
        self.assertIn("einzelne Claude-Aufruf", str(error.exception))
        self.assertEqual(json.loads((self.root / "hang/failure.json").read_text(encoding="utf-8"))["timeout_seconds"], 1)
        self.adapter.cancel_check = lambda: True
        with patch.dict(os.environ, {"PLA_CLAUDE_TEST": "hang"}), self.assertRaises(AppError) as error:
            self.call("cancel")
        self.assertEqual(error.exception.code, "interrupted")

    def test_oversized_schema_never_starts_the_cli(self):
        with patch.object(claude_code, "MAX_SCHEMA_CHARS", 10), self.assertRaises(AppError) as error:
            self.call("oversized")
        self.assertEqual(error.exception.code, "invalid_output_schema")
        self.assertFalse((self.root / "oversized/diagnostics.json").exists())

    def test_probe_keeps_topic_and_invalid_settings_are_rejected_before_start(self):
        result, metadata = self.adapter.probe("Thema ä", self.root / "probe")
        self.assertEqual(result.topic, "Thema ä")
        self.assertIsInstance(result, TextProbeOutput)
        self.assertEqual(metadata["provider"], "claude_code")
        with self.assertRaises(AppError):
            ClaudeCodeAdapter(RuntimeSettings(), reasoning_effort="ultra")
        with self.assertRaises(AppError):
            ClaudeCodeAdapter(RuntimeSettings(), model="--untrusted-flag")


class ClaudeHelperTests(unittest.TestCase):
    def test_block_window_uses_reported_reset_or_conservative_fallbacks(self):
        now = datetime(2026, 9, 19, 10, 0, tzinfo=timezone.utc)
        until, kind = claude_block_window("limit", rate_limit={"resetsAt": 1789825200, "rateLimitType": "five_hour"}, now=now)
        self.assertEqual(until, datetime.fromtimestamp(1789825200, timezone.utc))
        self.assertEqual(kind, "five_hour")
        until, kind = claude_block_window("You've hit your limit · resets 2026-09-19T14:30:00Z", now=now)
        self.assertEqual(until, datetime(2026, 9, 19, 14, 30, tzinfo=timezone.utc))
        self.assertEqual(kind, "unclear_limit")
        until, _ = claude_block_window("resets 1789825200", now=now)
        self.assertEqual(until, datetime.fromtimestamp(1789825200, timezone.utc))
        until, kind = claude_block_window("You've hit your weekly limit", now=now)
        self.assertEqual((until.weekday(), until.hour, kind), (0, 0, "weekly_limit"))
        self.assertEqual(until, datetime(2026, 9, 21, tzinfo=timezone.utc))
        until, kind = claude_block_window("Opus limit reached", now=now)
        self.assertEqual((until, kind), (now + timedelta(hours=5), "opus_limit"))
        until, kind = claude_block_window("rate limit 429", now=now)
        self.assertEqual((until, kind), (now + timedelta(minutes=30), "unclear_limit"))
        until, _ = claude_block_window("limit resets at 3pm", now=now)
        self.assertGreater(until, now)
        self.assertLessEqual(until - now, timedelta(days=1))

    def test_a_weekly_reset_with_its_date_is_read_as_that_date(self):
        """Review 2026-11-14: "resets Nov 18, 5pm" was read as the next Monday 00:00 UTC, so the block ended two days
        early and the next refusal blocked a fixed Claude run until the Monday after the real reset."""
        local = datetime(2026, 11, 14, 12, 0).astimezone()  # a Saturday, in this computer's time zone
        now = local.astimezone(timezone.utc)
        expected = local.replace(month=11, day=18, hour=17, minute=0).astimezone(timezone.utc)
        for text in ("You've hit your weekly limit · resets Nov 18, 5pm (Europe/Berlin)",
                     "You've hit your weekly limit · resets Nov 18 at 5pm", "weekly limit reached, resets November 18, 5:00 PM"):
            with self.subTest(text=text):
                until, kind = claude_block_window(text, now=now)
                self.assertEqual((until, kind), (expected, "weekly_limit"))
        # A date already past this year is next year's.
        until, _ = claude_block_window("weekly limit · resets Jan 2, 9am", now=now)
        self.assertEqual(until, local.replace(year=2027, month=1, day=2, hour=9, minute=0).astimezone(timezone.utc))
        # A date without a time of day starts that day.
        until, _ = claude_block_window("weekly limit · resets Nov 18", now=now)
        self.assertEqual(until, local.replace(day=18, hour=0, minute=0).astimezone(timezone.utc))

    def test_the_subscription_never_runs_on_another_endpoint_or_cloud_account(self):
        """Review 2026-11-14: a subscription call kept CLAUDE_CODE_USE_BEDROCK, _VERTEX, _FOUNDRY and
        ANTHROPIC_BASE_URL from the user's environment, so it could run on a cloud account or another endpoint outside
        every money limit; the login check read only the login method, not the API provider."""
        variables = {"CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_USE_VERTEX": "1", "CLAUDE_CODE_USE_FOUNDRY": "1",
                     "ANTHROPIC_BASE_URL": "https://elsewhere.example", "CLAUDE_CODE_OAUTH_TOKEN": "subscription-token"}
        with patch.dict(os.environ, variables):
            environment = claude_code.claude_environment("claude-opus-5-5")
        self.assertEqual([name for name in variables if name in environment], ["CLAUDE_CODE_OAUTH_TOKEN"],
                         "the subscription's own token stays; it is the login")
        adapter = ClaudeCodeAdapter(RuntimeSettings(), model="claude-opus-5")
        status = {"logged_in": True, "auth_method": "claude.ai", "subscription": "max"}
        for provider, accepted in (("firstParty", True), (None, True), ("bedrock", False), ("vertex", False)):
            with self.subTest(provider=provider), \
                    patch("podcast_automate.claude_code.login_status", return_value={**status, "api_provider": provider}), \
                    patch.object(adapter, "command", return_value=["claude"]):
                if accepted:
                    self.assertEqual(adapter.check_login(), "claude.ai")
                else:
                    with self.assertRaises(AppError) as error:
                        adapter.check_login()
                    self.assertEqual((error.exception.code, error.exception.status), ("subscription_required", "blocked"))

    def test_failure_classes(self):
        self.assertEqual(classify_claude_failure("Reached maximum budget ($1)", subtype="error_max_budget_usd").code, "claude_budget_cap")
        quota = classify_claude_failure("You've hit your limit", subtype="error_during_execution")
        self.assertEqual((quota.code, quota.status), ("claude_quota_exhausted", "waiting_for_quota"))
        # The CLI's status of a refused request is "rejected" (2.1.283 to 2.1.286); "allowed_warning" is not a block.
        limited = classify_claude_failure("", rate_limit={"status": "rejected", "resetsAt": 1789825200, "rateLimitType": "seven_day"})
        self.assertEqual(limited.details["reason"], "seven_day")
        self.assertEqual(classify_claude_failure("Not logged in").code, "authentication_required")
        self.assertEqual(classify_claude_failure("socket hang up").code, "claude_failed")
        # The CLI gave up bringing the answer into the schema (Asimov, 2026-10-02): repeated once by the pool.
        self.assertEqual(classify_claude_failure("", subtype="error_max_structured_output_retries").code, "claude_structured_output")
        cut = classify_claude_failure("API Error: Claude's response exceeded the 32000 output token maximum.", subtype="success")
        self.assertEqual((cut.code, cut.status, cut.details["reason"], cut.details["output_limit_tokens"]),
                         ("claude_output_limit", "blocked", "output_tokens", 32000))
        by_category = classify_claude_failure("", subtype="success", api_error="max_output_tokens")
        self.assertEqual((by_category.code, by_category.details["output_limit_tokens"]), ("claude_output_limit", None))
        window = classify_claude_failure("API Error: The model has reached its context window limit.", subtype="success")
        self.assertEqual((window.code, window.details["reason"]), ("claude_output_limit", "context_window"))

    def test_structured_fields_decide_before_whole_words_of_the_text(self):
        warning = {"status": "allowed_warning", "resetsAt": 1790000000, "rateLimitType": "seven_day"}
        refused = {"status": "rejected", "resetsAt": 1790000000, "rateLimitType": "seven_day"}
        cases = [
            # (message, keyword arguments, expected code); the first group are the review's demonstrations.
            ("(node:14290) Warning: a deprecated API is used", {}, "claude_failed"),
            ("Unexpected quotation mark in the answer", {}, "claude_failed"),
            ("The catalog in the prompt is long", {}, "claude_failed"),
            ("", {"subtype": "error_max_structured_output_retries", "rate_limit": warning}, "claude_structured_output"),
            ("OAuth token has expired. Please run /login", {"rate_limit": warning}, "authentication_required"),
            ("Claude's response exceeded the 32000 output token maximum.",
             {"subtype": "success", "api_error": "max_output_tokens", "rate_limit": warning}, "claude_output_limit"),
            ("socket hang up", {"rate_limit": warning}, "claude_failed"),
            # Structured fields that name the cause.
            ("", {"rate_limit": refused}, "claude_quota_exhausted"),
            ("You've hit your limit", {"api_error": "rate_limit"}, "claude_quota_exhausted"),
            ("", {"api_error": "authentication_failed"}, "authentication_required"),
            ("rate limit words", {"subtype": "error_max_structured_output_retries"}, "claude_structured_output"),
            # Whole words of the text still classify.
            ("API Error: 429 Too Many Requests", {}, "claude_quota_exhausted"),
            ("rate_limit_error: slow down", {}, "claude_quota_exhausted"),
            ("Organization quota used up", {}, "claude_quota_exhausted"),
            ("Please log in again", {}, "authentication_required"),
            ("Invalid API key · Please run /login", {}, "authentication_required"),
        ]
        for message, kwargs, code in cases:
            with self.subTest(message=message, **{key: str(value) for key, value in kwargs.items()}):
                self.assertEqual(classify_claude_failure(message, **kwargs).code, code)
        quota = classify_claude_failure("", rate_limit=refused)
        self.assertEqual((quota.details["blocked_until"], quota.details["reason"]),
                         (datetime.fromtimestamp(1790000000, timezone.utc).isoformat(), "seven_day"))

    def test_command_resolution_prefers_path_then_home_install_and_unwraps_npm_shims(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            native = home / ".local/bin/claude.exe"
            native.parent.mkdir(parents=True)
            native.touch()
            with patch("podcast_automate.claude_code.shutil.which", return_value=None), \
                    patch("podcast_automate.claude_code.Path.home", return_value=home), \
                    patch("podcast_automate.claude_code.platform.system", return_value="Windows"):
                self.assertEqual(claude_command(), [str(native)])
            shim = home / "claude.cmd"
            script = home / "node_modules/@anthropic-ai/claude-code/cli.js"
            script.parent.mkdir(parents=True)
            script.write_text("// fixture")
            with patch("podcast_automate.claude_code.shutil.which", side_effect=[str(shim), "node.exe"]):
                self.assertEqual(claude_command(), ["node.exe", str(script)])
            # The package since it ships a native binary (2.1.357): bin/claude.exe, no cli.js and no node needed.
            script.unlink()
            with patch("podcast_automate.claude_code.shutil.which", side_effect=[str(shim), "node.exe"]), \
                    self.assertRaises(AppError) as error:
                claude_command()
            self.assertEqual(error.exception.code, "unsupported_claude_launcher")
            packaged = script.parent / "bin/claude.exe"
            packaged.parent.mkdir()
            packaged.touch()
            with patch("podcast_automate.claude_code.shutil.which", side_effect=[str(shim), None]):
                self.assertEqual(claude_command(), [str(packaged)])
            with patch("podcast_automate.claude_code.shutil.which", return_value=None), \
                    patch("podcast_automate.claude_code.Path.home", return_value=home / "missing"):
                with self.assertRaises(AppError) as error:
                    claude_command()
                self.assertEqual(error.exception.code, "claude_missing")


if __name__ == "__main__":
    unittest.main()
