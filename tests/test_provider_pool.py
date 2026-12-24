"""Per-call provider choice in real runs: switch after a quota error, pause when both are out, fixed stays fixed."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from podcast_automate import subscriptions
from podcast_automate.cli import main
from podcast_automate.errors import AppError
from podcast_automate.models import RunManifest, RuntimeSettings, StageRecord, TextProbeOutput, TopicBrief
from podcast_automate.provider_pool import AdapterPool, check_adapter_versions, read_billing, text_generation_settings
from podcast_automate.runner import run_probe
from podcast_automate.research import run_research
from podcast_automate.run_budget import approve_text_switch, run_text_generation, saved_text_generation
from podcast_automate.script_budget import calls_per_episode
from podcast_automate.scripting import outline_hash, run_script
from podcast_automate.status_summary import ProgressDigest, update_summary
from podcast_automate.storage import init_project, read_yaml, write_json, write_yaml
from podcast_automate.studio import BriefProposal
from podcast_automate.studio_worker import perform, text_key
from tests import script_fixtures as fixtures
from tests import test_studio


def setUpModule():
    # Never touch ~/.podcast-automate from a test, whichever path a run takes. The store's folder goes with the module.
    folder = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(folder.cleanup)
    store_env = patch.dict(os.environ, {"PLA_SUBSCRIPTIONS_STORE": str(Path(folder.name) / "subscriptions.json")})
    store_env.start()
    unittest.addModuleCleanup(store_env.stop)


def snapshot(provider, *, available, usable=True, resets_at=None, reason=None):
    return {"provider": provider, "available": available, "usable": usable, "resets_at": resets_at,
            "blocked_until": resets_at if provider == "claude_code" else None, "reason": reason,
            "plan": "max" if provider == "claude_code" else "prolite", "windows": [], "login": {}}


class QuotaFakes:
    """Both subscriptions as the pool sees them; a quota failure flips the provider that raised it."""

    def __init__(self, test_case, *, codex=True, claude=True):
        self.codex, self.claude = codex, claude
        self.reset = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        self.claude_reset = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        folder = tempfile.TemporaryDirectory()
        test_case.addCleanup(folder.cleanup)
        store = Path(folder.name) / "subscriptions.json"
        for target in (patch.dict(os.environ, {"PLA_SUBSCRIPTIONS_STORE": str(store)}),
                       patch.object(subscriptions, "codex_quota", side_effect=self.codex_quota),
                       patch.object(subscriptions, "claude_quota", side_effect=self.claude_quota)):
            target.start()
            test_case.addCleanup(target.stop)

    def codex_quota(self, settings, *, refresh=False, clock=None):
        return snapshot("codex_cli", available=self.codex, resets_at=None if self.codex else self.reset,
                        reason=None if self.codex else "rate_limit_reached")

    def claude_quota(self, *, refresh=False, clock=None):
        return snapshot("claude_code", available=self.claude, resets_at=None if self.claude else self.claude_reset,
                        reason=None if self.claude else "opus_limit")


class AutomaticScriptRunTests(fixtures.ScriptProjectCase):
    def test_claude_limit_switches_the_failing_call_to_codex_without_repeating_finished_work(self):
        fakes = QuotaFakes(self)
        codex_calls, claude_calls = [], []

        def claude(adapter, prompt, output_type, directory, **kwargs):
            claude_calls.append((directory.name, adapter.model, adapter.reasoning_effort))
            if len(claude_calls) == 3:
                fakes.claude = False
                raise AppError("Claude-Abo-Kontingent erreicht", code="claude_quota_exhausted", status="waiting_for_quota")
            return self.model(prompt, output_type, directory, **kwargs)

        def codex(adapter, prompt, output_type, directory, **kwargs):
            codex_calls.append((directory.name, adapter.settings.codex_model, adapter.reasoning_effort))
            return self.model(prompt, output_type, directory, **kwargs)

        with patch("podcast_automate.scripting.CodexAdapter.structured", autospec=True, side_effect=codex), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            run = run_script(self.root, backend="auto")
        self.assertEqual(run.status, "completed")
        # The outline, the story material, the orientation sheet and its check, a critique, the script review and the
        # series review: the story agent's session runs on the Claude login beside the pool (D-184).
        self.assertEqual(len(self.calls), 7)
        self.assertEqual([c[0] for c in claude_calls], ["call_001", "call_002", "call_003"])
        self.assertEqual(claude_calls[0][1:], ("claude-haiku-5-5", "xhigh"))
        self.assertEqual(codex_calls[0], ("call_003", "gpt-6.3-astra", "xhigh"))
        self.assertEqual(len(codex_calls), 5)
        work = self.root / "runs" / run.run_id
        self.assertEqual(json.loads((work / "budget.json").read_text())["model_calls"], 1 + calls_per_episode() + 1)
        first = json.loads((work / "calls/call_001/provider_choice.json").read_text(encoding="utf-8"))
        self.assertEqual((first["provider"], first["mode"], first["reason"]), ("claude_code", "auto", "claude_available"))
        switched = json.loads((work / "calls/call_003/provider_choice.json").read_text(encoding="utf-8"))
        self.assertEqual(switched["provider"], "codex_cli")
        self.assertIn("claude_exhausted_until", switched["reason"])
        switch = json.loads((work / "calls/call_003/provider_switch.json").read_text(encoding="utf-8"))
        self.assertEqual((switch["from"], switch["to"], switch["error_code"]), ("claude_code", "codex_cli", "claude_quota_exhausted"))
        self.assertFalse((work / "calls/call_004/provider_switch.json").exists())
        request = json.loads((work / "script_request.json").read_text(encoding="utf-8"))
        self.assertEqual((request["text_generation"]["provider"], request["text_generation"]["prefer"]), ("auto", "claude_code"))
        self.assertEqual(request["text_generation"]["candidates"]["claude_code"], {"model": "claude-haiku-5-5", "reasoning_effort": "xhigh"})
        self.assertEqual(request["text_generation"]["adapter_versions"], {"claude_code": "claude_code.v1"})
        self.assertEqual(read_yaml(self.root / "reports/script_quality.yaml")["text_generation"]["provider"], "auto")
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("finished")), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=AssertionError("finished")):
            self.assertEqual(run_script(self.root, resume=True, run_id=run.run_id).status, "completed")

    def test_resume_rejects_a_changed_candidate_form_or_provider(self):
        QuotaFakes(self)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=self.model):
            planned = run_script(self.root, backend="auto", plan_only=True)
        work = self.root / "runs" / planned.run_id
        with self.assertRaises(AppError) as changed:
            run_script(self.root, resume=True, run_id=planned.run_id, backend="codex_cli")
        self.assertEqual(changed.exception.code, "inputs_changed")
        with self.assertRaises(AppError) as changed:
            run_script(self.root, resume=True, run_id=planned.run_id, reasoning_effort="max")
        self.assertEqual(changed.exception.code, "inputs_changed")
        request = json.loads((work / "script_request.json").read_text(encoding="utf-8"))
        request["text_generation"]["candidates"]["claude_code"]["reasoning_effort"] = "max"
        write_json(work / "script_request.json", request)
        with self.assertRaises(AppError) as changed:
            run_script(self.root, resume=True, run_id=planned.run_id, approved_plan_hash=outline_hash(work))
        self.assertEqual(changed.exception.code, "inputs_changed")

    def test_both_subscriptions_out_pauses_before_any_call_naming_the_earliest_reset(self):
        fakes = QuotaFakes(self, codex=False, claude=False)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("no call")), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=AssertionError("no call")):
            run = run_script(self.root, backend="auto")
        self.assertEqual(run.status, "waiting_for_quota")
        error = run.stages["planning"].error
        self.assertEqual(error.code, "subscriptions_exhausted")
        self.assertIn("Frühester Reset", error.message)
        self.assertIn("Codex", error.message)
        work = self.root / "runs" / run.run_id
        # The reservation of a call that never reached a provider is refunded, not charged.
        budget = json.loads((work / "budget.json").read_text())
        self.assertEqual((budget["model_calls"], budget["sequence"], budget["refunded"]), (0, 1, [1]))
        self.assertFalse((work / "calls/call_001/provider_choice.json").exists())
        fakes.codex = True
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            self.assertEqual(run_script(self.root, resume=True, run_id=run.run_id).status, "completed")

    def test_second_quota_failure_pauses_with_both_resets_and_keeps_the_call_directory(self):
        fakes = QuotaFakes(self, claude=False)

        def codex(prompt, output_type, directory, **kwargs):
            fakes.codex = False
            raise AppError("Abo-Kontingent erreicht", code="quota_exhausted", status="waiting_for_quota")

        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=codex), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=AssertionError("blocked")):
            run = run_script(self.root, backend="auto")
        self.assertEqual(run.status, "waiting_for_quota")
        self.assertEqual(run.stages["planning"].error.code, "subscriptions_exhausted")
        self.assertIn("Sperre bis", run.stages["planning"].error.message)
        # The manifest keeps the reset the automatic resume waits for (studio_worker, subscriptions.quota_retry_at).
        self.assertEqual(run.stages["planning"].error.details, {"earliest_reset": fakes.reset, "earliest_provider": "codex_cli"})
        work = self.root / "runs" / run.run_id
        choice = json.loads((work / "calls/call_001/provider_choice.json").read_text(encoding="utf-8"))
        self.assertEqual(choice["provider"], "codex_cli")
        self.assertFalse((work / "calls/call_001/provider_switch.json").exists())

    def test_an_unusable_subscription_hands_the_call_to_the_other_one_and_a_fixed_provider_still_stops(self):
        """2026-10-02: an expired login, a missing subscription login or too old a CLI stopped auto runs although the
        other subscription had quota. Under auto the call moves on and Claude is passed over while its note lasts."""
        QuotaFakes(self)
        claude_calls, codex_calls = [], []

        def claude(adapter, prompt, output_type, directory, **kwargs):
            claude_calls.append(directory.name)
            raise AppError("Claude-Anmeldung muss erneuert werden", code="authentication_required", status="blocked")

        def codex(adapter, prompt, output_type, directory, **kwargs):
            codex_calls.append(directory.name)
            return self.model(prompt, output_type, directory, **kwargs)

        with patch("podcast_automate.scripting.CodexAdapter.structured", autospec=True, side_effect=codex), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            run = run_script(self.root, backend="auto")
        self.assertEqual(run.status, "completed")
        self.assertEqual(claude_calls, ["call_001"], "after the switch the note keeps Claude out")
        self.assertEqual(codex_calls[0], "call_001")
        work = self.root / "runs" / run.run_id
        switch = json.loads((work / "calls/call_001/provider_switch.json").read_text(encoding="utf-8"))
        self.assertEqual((switch["from"], switch["to"], switch["error_code"]), ("claude_code", "codex_cli", "authentication_required"))
        self.assertEqual(subscriptions.unavailable_state("claude_code")["reason"], "authentication_required")
        second = json.loads((work / "calls/call_002/provider_choice.json").read_text(encoding="utf-8"))
        self.assertEqual(second["provider"], "codex_cli")
        self.assertIn("claude_unavailable (authentication_required)", second["reason"])
        with patch.object(subscriptions, "codex_quota", side_effect=AssertionError("no quota query")), \
                patch.object(subscriptions, "claude_quota", side_effect=AssertionError("no quota query")), \
                patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("no codex")), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            fixed = run_script(self.root, backend="claude_code")
        self.assertEqual((fixed.status, fixed.stages["planning"].error.code), ("blocked", "authentication_required"))

    def test_an_expired_login_beside_an_exhausted_subscription_asks_for_the_login(self):
        """2026-10-02 review: Claude's login had expired and Codex was out until its weekly reset; the run paused as
        'both subscriptions exhausted' until that reset instead of asking for 'claude auth login'."""
        QuotaFakes(self, codex=False)

        def claude(adapter, prompt, output_type, directory, **kwargs):
            raise AppError("Claude-Anmeldung muss erneuert werden: claude auth login", code="authentication_required",
                           status="blocked")
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("Codex is out")), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            run = run_script(self.root, backend="auto")
        self.assertEqual((run.status, run.stages["planning"].error.code), ("blocked", "authentication_required"))

    def test_a_claude_run_switched_by_the_user_continues_with_astra_and_keeps_its_work(self):
        """2026-09-29: Claude's seven-day window ran low while both projects were in the script review, and the user
        asked to let the runs continue with Astra. The switch changes who answers, not the run's inputs or work."""
        fakes = QuotaFakes(self)
        claude_calls, codex_calls = [], []

        def claude(adapter, prompt, output_type, directory, **kwargs):
            claude_calls.append(directory.name)
            if len(claude_calls) == 3:
                fakes.claude = False
                raise AppError("Claude-Abo-Kontingent erreicht", code="claude_quota_exhausted", status="waiting_for_quota")
            return self.model(prompt, output_type, directory, **kwargs)

        def codex(adapter, prompt, output_type, directory, **kwargs):
            codex_calls.append((adapter.settings.codex_model, adapter.reasoning_effort))
            return self.model(prompt, output_type, directory, **kwargs)

        with patch("podcast_automate.scripting.CodexAdapter.structured", autospec=True, side_effect=codex), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            run = run_script(self.root, backend="claude_code", reasoning_effort="medium")
            self.assertEqual((run.status, codex_calls), ("waiting_for_quota", []))
            work = self.root / "runs" / run.run_id
            finished = {path.name: path.read_bytes() for path in work.glob("drafts/*.json")}
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["approve", str(self.root), "--run-id", run.run_id, "--text-switch", "astra", "--json"]), 0)
            selection = json.loads(output.getvalue())["text_switch"]
            resumed = run_script(self.root, resume=True, run_id=run.run_id)
        self.assertEqual(resumed.status, "completed")
        self.assertEqual(resumed.input_hash, run.input_hash, "the inputs keep the selection the run started with")
        self.assertEqual(len(claude_calls), 3, "Astra is asked first now, and Claude is out anyway")
        # Every call at the run's level: no call of a story run has a stage level of its own (STAGE_EFFORT_CAPS).
        self.assertEqual(set(codex_calls), {("gpt-6.3-astra", "xhigh")})
        self.assertEqual((selection["provider"], selection["prefer"]), ("auto", "codex_cli"))
        # Claude works with the catalog default after a switch (Haiku 5.5 at xhigh, D-166), not the run's own level.
        self.assertEqual(selection["candidates"], {"codex_cli": {"model": "gpt-6.3-astra", "reasoning_effort": "xhigh"},
                                                   "claude_code": {"model": "claude-haiku-5-5", "reasoning_effort": "xhigh"}})
        self.assertEqual({path.name: path.read_bytes() for path in work.glob("drafts/*.json")} | finished,
                         {path.name: path.read_bytes() for path in work.glob("drafts/*.json")})
        request = json.loads((work / "script_request.json").read_text(encoding="utf-8"))
        self.assertEqual(request["text_generation"]["provider"], "claude_code")
        self.assertEqual(read_yaml(self.root / "reports/script_quality.yaml")["text_generation"]["provider"], "auto")

    def test_a_research_run_continues_with_the_chosen_provider_and_the_key_follows_the_choice(self):
        """Every text run may switch, not only script runs; a research run from the Codex default too."""
        research = self.research.run_id
        work = self.root / "runs" / research
        self.assertIsNone(saved_text_generation(work), "the fixture research ran on the Codex default")
        approve_text_switch(self.root, research, "claude")
        self.assertEqual(run_text_generation(work)["provider"], "claude_code")
        pools = []

        def pool(settings, selection, **kwargs):
            pools.append((selection, kwargs.get("api_key")))
            return AdapterPool(settings, selection, **kwargs)
        with patch("podcast_automate.research.AdapterPool", side_effect=pool):
            self.assertEqual(run_research(self.root, resume=True, run_id=research, api_key="test-key").status, "completed")
        self.assertEqual((pools[0][0]["provider"], pools[0][0]["reasoning_effort"], pools[0][1]), ("claude_code", "xhigh", None))
        with self.assertRaises(AppError) as unlisted:
            approve_text_switch(self.root, research, "openrouter", model="not/listed")
        self.assertEqual(unlisted.exception.code, "invalid_text_switch")
        with self.assertRaises(AppError) as unlimited:
            approve_text_switch(self.root, research, "openrouter", model="openai/gpt-6.3-astra")
        # A billed provider needs the run's money limit (D-146); the switch can set it at the same time.
        self.assertEqual(unlimited.exception.code, "cost_limit_required")
        chosen = approve_text_switch(self.root, research, "openrouter", model="openai/gpt-6.3-astra", cost_usd=20)
        self.assertEqual((chosen["provider"], chosen["model"], chosen["reasoning_effort"]),
                         ("openrouter", "openai/gpt-6.3-astra", "xhigh"))
        self.assertEqual(text_key(self.root, {"api_key": "test-key"}, research), "test-key")
        approve_text_switch(self.root, research, "astra")
        self.assertIsNone(text_key(self.root, {"api_key": "test-key"}, research), "the key goes only to OpenRouter")
        self.assertEqual(run_text_generation(work)["model"], "gpt-6.3-astra")
        # A research run moves to a named Claude model on the subscription and the next resume works with it (D-170).
        # Sonnet 5.5, which has no preset of its own since Sonnet 5.6 took it (D-291), keeps the family's level.
        for model in ("claude-sonnet-5-6", "claude-sonnet-5-5"):
            approve_text_switch(self.root, research, "claude", model=model)
            self.assertEqual({key: run_text_generation(work)[key] for key in ("provider", "model", "reasoning_effort")},
                             {"provider": "claude_code", "model": model, "reasoning_effort": "high"})
        # The advisor of a blocked question stays on Opus 5.6 at xhigh whatever Claude model answers.
        from podcast_automate.research_advisor import advisor_selection
        advisor = advisor_selection(run_text_generation(work))
        self.assertEqual((advisor["model"], advisor["reasoning_effort"]), ("claude-opus-5-6", "xhigh"))

    def test_fixed_providers_never_query_quota_and_claude_runs_use_claude_only(self):
        with patch.object(subscriptions, "codex_quota", side_effect=AssertionError("no quota query")), \
                patch.object(subscriptions, "claude_quota", side_effect=AssertionError("no quota query")), \
                patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            self.assertEqual(run_script(self.root).status, "completed")
        with self.assertRaises(AppError) as invalid:
            run_script(self.root, backend="auto", model="gpt-6-astra")
        self.assertEqual(invalid.exception.code, "invalid_backend")
        seen = []

        def claude(adapter, prompt, output_type, directory, **kwargs):
            seen.append((adapter.model, adapter.reasoning_effort))
            return self.model(prompt, output_type, directory, **kwargs)

        with patch.object(subscriptions, "codex_quota", side_effect=AssertionError("no quota query")), \
                patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("no codex")), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            run = run_script(self.root, backend="claude_code", reasoning_effort="max")
        self.assertEqual(run.status, "completed")
        # The run's level for every call: no call of a story run has a stage level of its own (STAGE_EFFORT_CAPS).
        self.assertEqual(set(seen), {("claude-haiku-5-5", "max")})
        request = json.loads((self.root / "runs" / run.run_id / "script_request.json").read_text(encoding="utf-8"))
        self.assertEqual(request["text_generation"]["adapter_version"], "claude_code.v1")
        choice = json.loads((self.root / "runs" / run.run_id / "calls/call_001/provider_choice.json").read_text(encoding="utf-8"))
        self.assertEqual((choice["provider"], choice["mode"]), ("claude_code", "fixed"))


class PoolUnitTests(unittest.TestCase):
    def test_a_search_through_perplexity_plans_runs_and_picks_only_from_the_results(self):
        """D-151: an OpenRouter model searches without a subscription. It plans the queries, Perplexity runs them, and
        the answer may name only addresses the search returned; an invented one is asked again with the defect named.
        Every step's money is a billing row: the model's in its folders, each Perplexity request at its price."""
        from podcast_automate.research_models import SourceCandidate
        from podcast_automate.research_tasks import QuestionSearch
        from podcast_automate.web_search import SearchPlan
        config = TopicBrief(topic="Thema")
        selection = text_generation_settings(config, backend="openrouter", model="openai/gpt-6-astra",
                                             web_search="perplexity")
        self.assertEqual((selection["web_search"], selection["web_search_version"]), ("perplexity", "perplexity_search.v1"))
        pool = AdapterPool(config.runtime, selection, api_key="or-key", perplexity_key="pplx-test-key-0123456789")
        self.assertEqual(pool.plan(search=True)[0], "openrouter")
        self.assertTrue(pool.billed(search=True))
        subscription = AdapterPool(config.runtime, text_generation_settings(config, backend="claude_code",
                                                                           web_search="perplexity"))
        self.assertEqual((subscription.billed(), subscription.billed(search=True)), (False, True))
        with self.assertRaises(AppError):
            check_adapter_versions({**selection, "web_search_version": "perplexity_search.v0"})

        def candidate(url):
            return SourceCandidate(url=url, title="T", authors=[], published_date="", rationale="r",
                                   primary_source=True, source_type="study")
        answers = [QuestionSearch(candidates=[candidate("https://invented.example/x")], limitations=[],
                                  executed_queries=["something else"]),
                   QuestionSearch(candidates=[candidate("https://EXAMPLE.org/paper/")], limitations=[],
                                  executed_queries=["something else"])]
        prompts = []

        def openrouter(adapter, prompt, output_type, directory, **kwargs):
            prompts.append((output_type.__name__, directory.name, prompt))
            if output_type is SearchPlan:
                return SearchPlan(queries=["energy models", "energy models", "critique"], languages=["en"]), \
                    {"separately_billed_cost": 0.01}
            return answers.pop(0), {"separately_billed_cost": 0.02}
        found = {"queries": ["energy models", "critique"], "request_id": "r1", "usd": 0.005, "elapsed_seconds": 0.1,
                 "results": [{"title": "Paper", "url": "https://example.org/paper", "snippet": "s", "date": None,
                              "last_updated": None}]}
        with tempfile.TemporaryDirectory() as temp, \
                patch("podcast_automate.openrouter.OpenRouterAdapter.structured", autospec=True, side_effect=openrouter), \
                patch("podcast_automate.web_search.PerplexitySearch.search", return_value=found) as search, \
                patch.object(subscriptions, "claude_quota", side_effect=AssertionError("no subscription")), \
                patch.object(subscriptions, "codex_quota", side_effect=AssertionError("no subscription")):
            directory = Path(temp) / "call_001"
            output, metadata = pool.structured("Find sources.\n{\"question\": \"q\"}", QuestionSearch, directory,
                                               prompt_version="question_search.v3", search=True)
            self.assertEqual(search.call_args.args[0], ["energy models", "critique"])
            self.assertEqual(output.executed_queries, ["energy models", "critique"])
            self.assertEqual([c.url for c in output.candidates], ["https://EXAMPLE.org/paper/"])
            self.assertIn("https://invented.example/x", prompts[-1][2], "the defect is named on the second ask")
            self.assertEqual(json.loads(prompts[1][2].splitlines()[-1])["task"], "Find sources.\n{\"question\": \"q\"}")
            self.assertEqual((metadata["search_provider"], metadata["research_performed"],
                              metadata["observed_search_queries"]), ("perplexity", True, ["energy models", "critique"]))
            saved = json.loads((directory / "search_results.json").read_text(encoding="utf-8"))
            self.assertEqual((saved["queries"], len(saved["results"])), (["energy models", "critique"], 1))
            rows = read_billing(directory)
            self.assertEqual(sorted((row["provider"], row["state"], row["usd"]) for row in rows),
                             [("openrouter", "priced", 0.01), ("openrouter", "priced", 0.02), ("openrouter", "priced", 0.02),
                              ("perplexity", "priced", 0.005)])

    def test_claude_on_the_key_is_fixed_billed_and_never_touches_the_subscription_store(self):
        """D-145: claude_api is its own provider, so no subscription rule applies to it: no quota query, no note in
        the store after a success or a rate limit, and every attempt leaves a billing row (D-148)."""
        config = TopicBrief(topic="Thema")
        selection = text_generation_settings(config, backend="claude_api", model="opus", reasoning_effort="high")
        self.assertEqual((selection["provider"], selection["model"], selection["adapter_version"]),
                         ("claude_api", "claude-opus-5-6", "claude_api.v1"))
        check_adapter_versions(selection)
        with self.assertRaises(AppError):
            check_adapter_versions({**selection, "adapter_version": "claude_code.v1"})
        pool = AdapterPool(config.runtime, selection, anthropic_key="sk-ant-test-key-0123456789")
        self.assertEqual(pool.plan(search=True)[:2], ("fixed", "claude_api"))
        self.assertTrue(pool.billed() and pool.billed(search=True))
        self.assertFalse(AdapterPool(config.runtime, text_generation_settings(config, backend="claude_code")).billed())
        openrouter = AdapterPool(config.runtime, text_generation_settings(config, backend="openrouter",
                                                                         model="openai/gpt-6-astra"), api_key="k")
        self.assertEqual((openrouter.billed(), openrouter.billed(search=True)), (True, False))
        answer = TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz")
        stall = AppError("hängt", code="stall")
        limit = AppError("Ratenlimit", code="anthropic_rate_limit", status="waiting_for_quota",
                         details={"provider": "claude_api"})
        keys = []

        def call(adapter, *args, **kwargs):
            keys.append((adapter.auth, adapter._key.get_secret_value()))
            if len(keys) == 1:
                raise stall
            return answer, {"separately_billed_cost": 0.42}
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(subscriptions, "claude_quota", side_effect=AssertionError("no quota query")), \
                patch.object(subscriptions, "update_store", side_effect=AssertionError("no store write")), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True,
                      side_effect=call) as structured:
            directory = Path(temp) / "call"
            self.assertEqual(pool.structured("Prompt", TextProbeOutput, directory, prompt_version="test")[0], answer)
            rows = read_billing(directory)
            self.assertEqual([(row["state"], row["usd"], row["code"]) for row in rows],
                             [("unpriced", None, "stall"), ("priced", 0.42, None)])
            self.assertEqual(set(keys), {("api_key", "sk-ant-test-key-0123456789")})
            structured.side_effect = limit
            with self.assertRaises(AppError) as error:
                pool.structured("Prompt", TextProbeOutput, Path(temp) / "limit", prompt_version="test")
            self.assertEqual(error.exception.code, "anthropic_rate_limit")
            self.assertEqual(read_billing(Path(temp) / "limit")[0]["state"], "free")

    def test_openrouter_text_keeps_openrouter_but_research_uses_the_subscription_rule(self):
        config = TopicBrief(topic="Thema")
        pool = AdapterPool(config.runtime, text_generation_settings(config, backend="openrouter", model="openai/gpt-6-astra"),
                           api_key="test-key")
        self.assertEqual(pool.plan()[0], "openrouter")
        mode, prefer, candidates = pool.plan(search=True)
        self.assertEqual((mode, prefer, set(candidates)), ("auto", "claude_code", {"codex_cli", "claude_code"}))
        auto = text_generation_settings(config, backend="auto")
        self.assertEqual(auto["candidates"]["codex_cli"], {"model": "gpt-6.3-astra", "reasoning_effort": "xhigh"})
        # Haiku 5.5 at xhigh replaced Sonnet 5.5 at high as the Claude default on 2026-10-07 (the user's choice, D-166).
        self.assertEqual(auto["candidates"]["claude_code"], {"model": "claude-haiku-5-5", "reasoning_effort": "xhigh"})
        self.assertEqual(auto["prefer"], "claude_code")
        self.assertIsNone(auto["model"])
        # One level both subscriptions know applies to both candidates; a level only one knows is refused.
        high = text_generation_settings(config, backend="auto", reasoning_effort="high")
        self.assertEqual(high["candidates"]["codex_cli"], {"model": "gpt-6.3-astra", "reasoning_effort": "high"})
        self.assertEqual(high["candidates"]["claude_code"], {"model": "claude-haiku-5-5", "reasoning_effort": "high"})
        for kwargs in ({"model": "x"}, {"reasoning_effort": "max"}, {"max_output_tokens": 10}):
            with self.subTest(kwargs=kwargs), self.assertRaises(AppError):
                text_generation_settings(config, backend="auto", **kwargs)
        claude = text_generation_settings(config, backend="claude_code")
        self.assertEqual((claude["model"], claude["reasoning_effort"]), ("claude-haiku-5-5", "xhigh"))
        with self.assertRaises(AppError):
            text_generation_settings(config, backend="claude_code", model="anthropic/claude-fable-5.1")
        # The bare aliases name the newest model of their family; Opus and Sonnet stay selectable next to the Haiku default.
        self.assertEqual(text_generation_settings(config, backend="claude_code", model="opus")["model"], "claude-opus-5-6")
        self.assertEqual(text_generation_settings(config, backend="claude_code", model="sonnet")["model"], "claude-sonnet-5-6")
        self.assertEqual(text_generation_settings(config, backend="claude_code", model="haiku")["model"], "claude-haiku-5-5")
        # A named Opus 5 stays Opus 5.
        self.assertEqual(text_generation_settings(config, backend="claude_code", model="anthropic/claude-opus-5")["model"],
                         "claude-opus-5")


    def test_a_busy_quota_store_never_costs_a_paid_answer_or_hides_the_providers_error(self):
        """2026-10-02: the store lock timed out after Claude had answered; project_busy dropped the answer, and a
        resume paid for it again."""
        config = TopicBrief(topic="Thema")
        answer = TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz")
        busy = AppError("Für dieses Projekt läuft bereits ein Auftrag.", code="project_busy", status="blocked")
        pool = AdapterPool(config.runtime, text_generation_settings(config, backend="claude_code"))
        with tempfile.TemporaryDirectory() as temp, patch.object(subscriptions, "update_store", side_effect=busy), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured",
                      return_value=(answer, {"rate_limit": {"status": "allowed", "window": "five_hour"}})):
            self.assertEqual(pool.structured("Prompt", TextProbeOutput, Path(temp) / "ok", prompt_version="test")[0], answer)
        quota = AppError("Claude-Abo-Kontingent erreicht", code="claude_quota_exhausted", status="waiting_for_quota")
        with tempfile.TemporaryDirectory() as temp, patch.object(subscriptions, "update_store", side_effect=busy), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=quota), \
                self.assertRaises(AppError) as error:
            pool.structured("Prompt", TextProbeOutput, Path(temp) / "quota", prompt_version="test")
        self.assertEqual(error.exception.code, "claude_quota_exhausted")
        self.assertEqual(error.exception.details["provider"], "claude_code")

    def test_a_codex_call_that_fails_for_an_unnamed_reason_moves_to_claude_under_auto(self):
        """2026-10-04: the Codex account fell to the free plan, every call of the Transformer run (Codex first) failed
        two seconds after its start as codex_failed, and the run stopped three times with Claude ready. Under auto the
        call now moves to Claude and Codex is passed over for a while; a fixed Codex choice still stops."""
        config = TopicBrief(topic="Thema")
        answer = TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz")
        failed = AppError("Codex-Aufruf fehlgeschlagen: model not available on your plan.", code="codex_failed",
                          details={"provider_message": "model not available on your plan"})
        astra_first = {**text_generation_settings(config, backend="auto"), "prefer": "codex_cli"}
        QuotaFakes(self)
        with tempfile.TemporaryDirectory() as temp, \
                patch("podcast_automate.provider_pool.CodexAdapter.structured", side_effect=failed), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", return_value=(answer, {})):
            folder = Path(temp) / "auto"
            output, _ = AdapterPool(config.runtime, astra_first).structured("Prompt", TextProbeOutput, folder,
                                                                           prompt_version="test")
            self.assertEqual(output, answer)
            self.assertEqual(json.loads((folder / "provider_choice.json").read_text(encoding="utf-8"))["provider"],
                             "claude_code")
            switch = json.loads((folder / "provider_switch.json").read_text(encoding="utf-8"))
            self.assertEqual((switch["from"], switch["to"], switch["error_code"]), ("codex_cli", "claude_code", "codex_failed"))
            self.assertIn("model not available on your plan", switch["message"])
            self.assertEqual(subscriptions.unavailable_state("codex_cli")["reason"], "codex_failed")
            # The next call goes to Claude at once while the note holds.
            with patch("podcast_automate.provider_pool.CodexAdapter.structured", side_effect=AssertionError("passed over")):
                AdapterPool(config.runtime, astra_first).structured("Prompt", TextProbeOutput, Path(temp) / "next",
                                                                    prompt_version="test")
            with patch("podcast_automate.provider_pool.CodexAdapter.structured", side_effect=failed), \
                    self.assertRaises(AppError) as fixed:
                AdapterPool(config.runtime, text_generation_settings(config, backend="codex_cli")).structured(
                    "Prompt", TextProbeOutput, Path(temp) / "fixed", prompt_version="test")
        self.assertEqual(fixed.exception.code, "codex_failed")

    def test_a_failed_claude_turn_moves_to_codex_under_auto_and_a_fixed_claude_choice_still_stops(self):
        """D-155: two claude_failed stops of the 2026-09-30 series waited for a resume by hand, unlike a failed Codex
        turn (D-130). A failed turn's output is lost either way, so under auto the call moves; a fixed choice stops."""
        config = TopicBrief(topic="Thema")
        answer = TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz")
        failed = AppError("Claude-Aufruf fehlgeschlagen: socket hang up.", code="claude_failed")
        claude_first = {**text_generation_settings(config, backend="auto"), "prefer": "claude_code"}
        QuotaFakes(self)
        with tempfile.TemporaryDirectory() as temp, \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=failed), \
                patch("podcast_automate.provider_pool.CodexAdapter.structured", return_value=(answer, {})):
            folder = Path(temp) / "auto"
            output, _ = AdapterPool(config.runtime, claude_first).structured("Prompt", TextProbeOutput, folder,
                                                                            prompt_version="test")
            self.assertEqual(output, answer)
            switch = json.loads((folder / "provider_switch.json").read_text(encoding="utf-8"))
            self.assertEqual((switch["from"], switch["to"], switch["error_code"]), ("claude_code", "codex_cli", "claude_failed"))
            self.assertEqual(subscriptions.unavailable_state("claude_code")["reason"], "claude_failed")
            with self.assertRaises(AppError) as fixed:
                AdapterPool(config.runtime, text_generation_settings(config, backend="claude_code")).structured(
                    "Prompt", TextProbeOutput, Path(temp) / "fixed", prompt_version="test")
        self.assertEqual(fixed.exception.code, "claude_failed")
        self.assertFalse((Path(temp) / "fixed/provider_switch.json").exists())

    def test_a_failed_turn_without_another_usable_subscription_leaves_no_note_for_the_next_call(self):
        """Review 2026-11-14: with Codex not installed, one claude_failed noted Claude unusable for ten minutes, and
        every automatic job of the computer stopped at its first call with "not installed or not logged in"."""
        config = TopicBrief(topic="Thema")
        answer = TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz")
        failed = AppError("Claude-Aufruf fehlgeschlagen: Overloaded.", code="claude_failed")
        claude_first = {**text_generation_settings(config, backend="auto"), "prefer": "claude_code"}
        missing = {**snapshot("codex_cli", available=False, usable=False, reason="codex_missing")}
        with tempfile.TemporaryDirectory() as temp, \
                patch.dict(os.environ, {"PLA_SUBSCRIPTIONS_STORE": str(Path(temp) / "subscriptions.json")}), \
                patch.object(subscriptions, "codex_quota", return_value=missing), \
                patch.object(subscriptions, "claude_quota", return_value=snapshot("claude_code", available=True)), \
                patch("podcast_automate.provider_pool.CodexAdapter.structured", side_effect=AssertionError("no Codex")):
            with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=failed), \
                    self.assertRaises(AppError) as error:
                AdapterPool(config.runtime, claude_first).structured("Prompt", TextProbeOutput, Path(temp) / "first",
                                                                     prompt_version="test")
            self.assertEqual(error.exception.code, "claude_failed")
            self.assertIsNone(subscriptions.unavailable_state("claude_code"))
            with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", return_value=(answer, {})):
                output, _ = AdapterPool(config.runtime, claude_first).structured("Prompt", TextProbeOutput,
                                                                                 Path(temp) / "next", prompt_version="test")
            self.assertEqual(output, answer)
            # A login failure is noted as before: the next choice checks the login afresh.
            login = AppError("Claude-Anmeldung muss erneuert werden", code="authentication_required", status="blocked")
            with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=login), \
                    self.assertRaises(AppError):
                AdapterPool(config.runtime, claude_first).structured("Prompt", TextProbeOutput, Path(temp) / "login",
                                                                     prompt_version="test")
            self.assertEqual(subscriptions.unavailable_state("claude_code")["reason"], "authentication_required")

    def test_an_openrouter_attempt_that_may_have_run_without_a_cost_counts_at_the_estimate(self):
        """Review 2026-11-14: an OpenRouter call ended by its time limit or a broken stream after the request was sent
        left a "free" billing row, so the money limit never saw what OpenRouter billed for it."""
        config = TopicBrief(topic="Thema")
        pool = AdapterPool(config.runtime, text_generation_settings(config, backend="openrouter", model="openai/gpt-6-astra"),
                           api_key="test-key")
        cases = [(AppError("Zeitlimit", code="openrouter_connection", status="blocked", details={"billed_unknown": True}),
                  "unpriced"),
                 (AppError("Strom abgebrochen", code="invalid_model_output", status="blocked",
                           details={"billed_unknown": True}), "unpriced"),
                 (AppError("Nicht erreichbar", code="openrouter_connection", status="blocked"), "free"),
                 (AppError("Ratenlimit", code="openrouter_rate_limit", status="waiting_for_quota"), "free")]
        with tempfile.TemporaryDirectory() as temp:
            for number, (failure, state) in enumerate(cases):
                with self.subTest(code=failure.code, state=state), \
                        patch("podcast_automate.provider_pool.OpenRouterAdapter.structured", side_effect=failure), \
                        self.assertRaises(AppError):
                    pool.structured("Prompt", TextProbeOutput, Path(temp) / f"call_{number}", prompt_version="test")
                self.assertEqual([row["state"] for row in read_billing(Path(temp) / f"call_{number}")], [state])

    def test_a_call_on_the_key_gets_at_most_the_money_its_run_has_left(self):
        from podcast_automate.models import ResearchLimits
        from podcast_automate.research import reserve_call
        config = TopicBrief(topic="Thema")
        pool = AdapterPool(config.runtime, text_generation_settings(config, backend="claude_api"), anthropic_key="k")
        answer = TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz")
        caps = []

        def call(adapter, *args, **kwargs):
            caps.append((adapter.max_budget_usd, adapter.money_limited))
            return answer, {"separately_billed_cost": 0.1}
        with tempfile.TemporaryDirectory() as temp, \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=call):
            work = Path(temp)
            limits = ResearchLimits(cost_usd=20.0)
            for spent in (0.0, 17.5):
                write_json(work / "budget.json", {"model_calls": 1, "search_rounds": 0, "billed_usd": spent})
                number = reserve_call(work, limits, billed=True)
                for folder in (f"calls/call_{number:03d}", f"calls/call_{number:03d}/search_plan"):
                    pool.structured("Prompt", TextProbeOutput, work / folder, prompt_version="test")
            # A probe has no budget, so its call keeps the cap per call.
            pool.structured("Prompt", TextProbeOutput, work / "a/b/c/d/probe", prompt_version="test")
        self.assertEqual(caps, [(12.0, False)] * 2 + [(2.5, True)] * 2 + [(12.0, False)])

    def test_with_extra_usage_a_refused_claude_call_still_names_claudes_reset(self):
        """Review 2026-12-23: the switch passes over the stored block, so Claude's snapshot read as ready and the pause
        named Codex's weekly reset, days after Claude's."""
        config = TopicBrief(topic="Thema")
        reset = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        week = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        refused = AppError("Limit", code="claude_quota_exhausted", status="waiting_for_quota",
                           details={"provider": "claude_code", "blocked_until": reset, "reason": "five_hour"})
        claude_first = {**text_generation_settings(config, backend="auto"), "prefer": "claude_code"}
        with tempfile.TemporaryDirectory() as temp, \
                patch.dict(os.environ, {"PLA_SUBSCRIPTIONS_STORE": str(Path(temp) / "subscriptions.json")}), \
                patch.object(subscriptions, "codex_quota", return_value=snapshot("codex_cli", available=False,
                                                                                 resets_at=week, reason="window_exhausted")), \
                patch.object(subscriptions, "claude_quota",
                             return_value={**snapshot("claude_code", available=True), "extra_usage": True}), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=refused), \
                self.assertRaises(AppError) as paused:
            AdapterPool(config.runtime, claude_first).structured("Prompt", TextProbeOutput, Path(temp) / "call",
                                                                 prompt_version="test")
        self.assertEqual((paused.exception.code, paused.exception.details["earliest_provider"]),
                         ("subscriptions_exhausted", "claude_code"))
        self.assertEqual(subscriptions.quota_retry_at(paused.exception), reset)
        self.assertNotIn("bereit", str(paused.exception))

    def test_a_prompt_too_large_for_claude_without_a_usable_codex_is_no_quota_pause(self):
        config = TopicBrief(topic="Thema")
        prompt = "x" * 1_500_001
        reset = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        blocked = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        cases = [(snapshot("codex_cli", available=False, usable=False, reason="codex_missing"),
                  snapshot("claude_code", available=True), ("prompt_too_large", "blocked"), None),
                 # With a Codex login the call waits for Codex; Claude's earlier reset changes nothing for this prompt.
                 (snapshot("codex_cli", available=False, resets_at=reset, reason="window_exhausted"),
                  snapshot("claude_code", available=False, resets_at=blocked, reason="opus_limit"),
                  ("subscriptions_exhausted", "waiting_for_quota"), reset)]
        for codex, claude, expected, earliest in cases:
            with self.subTest(codex=codex["reason"]), tempfile.TemporaryDirectory() as temp, \
                    patch.dict(os.environ, {"PLA_SUBSCRIPTIONS_STORE": str(Path(temp) / "subscriptions.json")}), \
                    patch.object(subscriptions, "codex_quota", return_value=codex), \
                    patch.object(subscriptions, "claude_quota", return_value=claude), \
                    self.assertRaises(AppError) as error:
                AdapterPool(config.runtime, text_generation_settings(config, backend="auto")).structured(
                    prompt, TextProbeOutput, Path(temp) / "call", prompt_version="test")
            self.assertEqual((error.exception.code, error.exception.status), expected)
            self.assertEqual(error.exception.details.get("earliest_reset"), earliest)

    def test_a_perplexity_failure_after_the_planning_step_leaves_a_receipt(self):
        """The planning step was answered, so a resume must not refund the call as one a killed worker left."""
        from podcast_automate.research_tasks import QuestionSearch
        from podcast_automate.web_search import SearchPlan
        config = TopicBrief(topic="Thema")
        pool = AdapterPool(config.runtime, text_generation_settings(config, backend="claude_code", web_search="perplexity"),
                           perplexity_key="pplx-test-key-0123456789")
        plan = (SearchPlan(queries=["q"], languages=[]), {})
        with tempfile.TemporaryDirectory() as temp, \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", return_value=plan), \
                patch("podcast_automate.web_search.PerplexitySearch.search",
                      side_effect=AppError("Nicht erreichbar", code="perplexity_failed")), \
                self.assertRaises(AppError):
            try:
                pool.structured("Find.\n{}", QuestionSearch, Path(temp) / "call_001", prompt_version="t", search=True)
            finally:
                receipt = json.loads((Path(temp) / "call_001/failure.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["code"], "perplexity_failed")

    def test_a_research_call_without_an_observed_search_is_repeated_once_on_the_same_provider(self):
        """D-155: search_not_observed stopped runs four times where a resume usually passed; it is now asked once more
        in the same call, with a receipt, and a second miss stops as before."""
        config = TopicBrief(topic="Thema")
        answer = TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz")
        missed = AppError("Kein Websuch-Ereignis im Claude-Lauf nachgewiesen. Recherche nicht übernommen.",
                          code="search_not_observed", status="blocked")
        pool = AdapterPool(config.runtime, text_generation_settings(config, backend="claude_code"))
        with tempfile.TemporaryDirectory() as temp:
            with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=[missed, (answer, {})]) as call:
                output, _ = pool.structured("Prompt", TextProbeOutput, Path(temp) / "once", prompt_version="test", search=True)
            self.assertEqual((output, call.call_count), (answer, 2))
            receipt = json.loads((Path(temp) / "once/search_retry.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["provider"], "claude_code")
            with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=[missed, missed]) as call, \
                    self.assertRaises(AppError) as twice:
                pool.structured("Prompt", TextProbeOutput, Path(temp) / "twice", prompt_version="test", search=True)
        self.assertEqual((twice.exception.code, call.call_count), ("search_not_observed", 2))

    def test_a_login_check_asks_the_cli_afresh_without_a_model_call(self):
        """D-155: the Studio resumes a run stopped for an expired login once this check passes (studio.resume_after_login)."""
        settings = RuntimeSettings()
        asked = []

        def claude(*, refresh=False, clock=None):
            asked.append(("claude_code", refresh))
            return snapshot("claude_code", available=False, usable=True, reason="opus_limit")

        def codex(given, *, refresh=False, clock=None):
            asked.append(("codex_cli", refresh, given is settings))
            return snapshot("codex_cli", available=True, usable=False, reason="authentication_required")
        with patch.object(subscriptions, "claude_quota", side_effect=claude), \
                patch.object(subscriptions, "codex_quota", side_effect=codex):
            # Logged in with its quota spent still counts: the quota pause is the scheduler's other rule.
            self.assertTrue(subscriptions.logged_in("claude_code"))
            self.assertFalse(subscriptions.logged_in("codex_cli", settings))
            self.assertFalse(subscriptions.logged_in("codex_cli"))
            self.assertFalse(subscriptions.logged_in("openrouter", settings))
        self.assertEqual(asked, [("claude_code", True), ("codex_cli", True, True)])

    def test_a_fixed_codex_quota_error_names_its_provider_without_a_quota_query(self):
        config = TopicBrief(topic="Thema")
        pool = AdapterPool(config.runtime, text_generation_settings(config, backend="codex_cli"))
        quota = AppError("Abo-Kontingent erreicht", code="quota_exhausted", status="waiting_for_quota")
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(subscriptions, "codex_quota", side_effect=AssertionError("no quota query")), \
                patch("podcast_automate.provider_pool.CodexAdapter.structured", side_effect=quota), \
                self.assertRaises(AppError) as error:
            pool.structured("Prompt", TextProbeOutput, Path(temp) / "quota", prompt_version="test")
        self.assertEqual(error.exception.details, {"provider": "codex_cli"})

    def test_an_expression_call_asks_at_its_stage_level_and_records_the_runs(self):
        config = TopicBrief(topic="Thema")
        seen = []

        def claude(adapter, prompt, output_type, directory, **kwargs):
            seen.append((kwargs["prompt_version"], adapter.reasoning_effort))
            return TextProbeOutput(topic="Thema", focus_questions=["Warum?"], note="Kurz"), {}

        with tempfile.TemporaryDirectory() as temp:
            for effort in ("xhigh", "low"):
                pool = AdapterPool(config.runtime, text_generation_settings(config, backend="claude_code",
                                                                            reasoning_effort=effort))
                with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
                    # The listener readback, capped too, ended with the writing prompt (D-184): its family is no
                    # stage of its own any more and keeps the run's level.
                    for version in ("listener_readback.v2", "audio_expression.v1", "script_review.v9-gaps-notes"):
                        directory = Path(temp) / effort / version
                        pool.structured("Prompt", TextProbeOutput, directory, prompt_version=version)
                        choice = json.loads((directory / "provider_choice.json").read_text(encoding="utf-8"))
                        capped = effort == "xhigh" and version.startswith("audio_expression")
                        self.assertEqual(choice.get("run_effort"), "xhigh" if capped else None)
        # Evidence reviews keep the run's level; a level already below the cap stays as it is.
        self.assertEqual(seen, [("listener_readback.v2", "xhigh"), ("audio_expression.v1", "medium"),
                                ("script_review.v9-gaps-notes", "xhigh"), ("listener_readback.v2", "low"),
                                ("audio_expression.v1", "low"), ("script_review.v9-gaps-notes", "low")])


class ProbeCliAndDoctorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "Projekt ä"
        init_project(self.root, TopicBrief(topic="Energiebasierte Modelle"))

    def invoke(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(list(args))
        return code, json.loads(output.getvalue())

    def test_text_probe_with_claude_binds_the_backend_to_the_run(self):
        result = TextProbeOutput(topic="Energiebasierte Modelle", focus_questions=["Warum?"], note="Keine Recherche")
        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", return_value=(result, {"provider": "claude_code"})), \
                patch("podcast_automate.runner.CodexAdapter.probe", side_effect=AssertionError("no codex")):
            code, data = self.invoke("text-probe", str(self.root), "--backend", "claude_code", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["status"], "completed")
        run_id = data["run"]["run_id"]
        self.assertEqual(json.loads((self.root / "runs" / run_id / "probe_request.json").read_text())["backend"], "claude_code")
        self.assertTrue((self.root / "probes/text" / run_id / "metadata.json").is_file())
        with self.assertRaises(AppError) as changed:
            run_probe(self.root, resume=True, run_id=run_id, backend="codex_cli")
        self.assertEqual(changed.exception.code, "inputs_changed")
        code, data = self.invoke("resume", str(self.root), "--run-id", run_id, "--api-key", "--json")
        self.assertEqual((code, data["code"]), (1, "invalid_backend"))
        # A key given as a value is refused before anything else (2026-10-02: the process list shows it).
        code, data = self.invoke("resume", str(self.root), "--run-id", run_id, "--api-key", "x", "--json")
        self.assertEqual((code, data["code"]), (1, "invalid_request"))

    def test_quota_command_and_doctor_report_both_subscriptions(self):
        overview = {"checked_at": "2026-09-19T10:00:00+00:00", "any_usable": True, "any_available": False,
                    "codex_cli": snapshot("codex_cli", available=False, resets_at="2026-09-22T20:31:18+00:00", reason="rate_limit_reached"),
                    "claude_code": snapshot("claude_code", available=False, usable=False, reason="authentication_required"),
                    "lines": ["Codex-Abo (prolite): kein Kontingent", "Claude-Abo: nicht nutzbar"]}
        with patch("podcast_automate.subscriptions.quota_overview", return_value=overview):
            code, data = self.invoke("quota", "--json")
        self.assertEqual(code, 2)
        self.assertEqual(data["status"], "waiting_for_quota")
        self.assertEqual(data["lines"][0], "Codex-Abo (prolite): kein Kontingent")
        available = {**overview, "any_available": True,
                     "claude_code": {**snapshot("claude_code", available=True), "login": {"cli_version": "2.1.354"}}}
        with patch("podcast_automate.doctor.quota_overview", return_value=available), \
                patch("podcast_automate.doctor.CodexAdapter.check_login",
                      side_effect=AppError("codex login", code="authentication_required", status="blocked")):
            code, data = self.invoke("doctor", "--skip-tts", "--json")
        names = {check["name"]: check for check in data["checks"]}
        self.assertFalse(names["codex_login"]["ok"])
        self.assertTrue(names["claude_login"]["ok"])
        self.assertIn("2.1.354", names["claude_login"]["detail"])
        self.assertTrue(names["subscription_quota"]["ok"])
        self.assertTrue(names["story_writer"]["ok"])
        self.assertTrue(data["ready"])
        self.assertEqual(code, 0)
        # A login on a Claude Code too old for the story agent's model researches, but writes no script.
        outdated = {**available, "claude_code": {**available["claude_code"], "login": {"cli_version": "2.1.353"}}}
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}), \
                patch("podcast_automate.doctor.quota_overview", return_value=outdated), \
                patch("podcast_automate.doctor.CodexAdapter.check_login", return_value="ChatGPT"):
            code, data = self.invoke("doctor", "--skip-tts", "--json")
        names = {check["name"]: check for check in data["checks"]}
        self.assertEqual((code, names["claude_login"]["ok"], names["story_writer"]["ok"]), (1, True, False))
        self.assertIn("claude update", names["story_writer"]["detail"])
        with patch("podcast_automate.doctor.quota_overview", return_value=overview), \
                patch("podcast_automate.doctor.CodexAdapter.check_login",
                      side_effect=AppError("codex login", code="authentication_required", status="blocked")):
            code, data = self.invoke("doctor", "--skip-tts", "--json")
        self.assertFalse(data["ready"])
        # Codex alone researches, but no script gets written without Claude Code (review 2026-12-23).
        environment = {key: "" for key in ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")}
        with patch.dict(os.environ, environment), \
                patch("podcast_automate.doctor.quota_overview", return_value={**overview, "any_available": True}), \
                patch("podcast_automate.doctor.CodexAdapter.check_login", return_value="ChatGPT"):
            code, data = self.invoke("doctor", "--skip-tts", "--json")
        writer = next(check for check in data["checks"] if check["name"] == "story_writer")
        self.assertEqual((code, data["ready"], writer["ok"]), (1, False, False))
        self.assertIn("claude auth login", writer["detail"])


class StatusAndStudioTests(unittest.TestCase):
    # The Studio's server and request helper only; inheriting StudioHttpTests ran all its tests a second time.
    setUp = test_studio.StudioHttpTests.setUp
    request = test_studio.StudioHttpTests.request

    def test_status_digest_follows_the_run_provider(self):
        work = self.root / "runs/run_test"
        job = {"id": "job_one", "status": "running", "run": {"run_id": "run_test", "kind": "script", "status": "running",
               "stages": {"planning": {"status": "running"}}}}
        write_json(self.root / "studio/job.json", job)
        write_json(work / "budget.json", {"model_calls": 1, "search_rounds": 0})
        digest = ProgressDigest(summary="Der Plan entsteht.", evidence_ids=["stage"])
        seen = []

        def claude(adapter, prompt, output_type, directory, **kwargs):
            seen.append((adapter.model, adapter.reasoning_effort, adapter.settings.text_timeout_seconds, adapter.max_budget_usd))
            return digest, {"provider": "claude_code", "requested_model": adapter.model}

        write_json(work / "script_request.json", {"text_generation": {"provider": "claude_code", "model": "claude-opus-5"}})
        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            update_summary(self.root, job, clock=lambda: 1000)
        self.assertEqual(seen, [("claude-haiku-4-5", "low", 90, 1.0)])
        state = json.loads((work / "status_reports/state.json").read_text(encoding="utf-8"))
        self.assertEqual((state["provider"], state["model"]), ("claude_code", "claude-haiku-4-5"))
        QuotaFakes(self, codex=False)
        write_json(work / "calls/call_002/output_schema.json", {"title": "TeachingPlan"})
        write_json(work / "script_request.json", {"text_generation": {"provider": "auto", "prefer": "codex_cli", "candidates": {}}})
        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude), \
                patch("podcast_automate.status_summary.CodexAdapter.structured", side_effect=AssertionError("codex is out")):
            update_summary(self.root, job, clock=lambda: 2000)
        self.assertEqual(len(seen), 2)
        state = json.loads((work / "status_reports/state.json").read_text(encoding="utf-8"))
        self.assertEqual((state["provider"], state["model"]), ("claude_code", "claude-haiku-4-5"))

    def test_worker_uses_claude_or_the_rule_for_the_assistant_and_research(self):
        proposal = BriefProposal(message="Vorschlag", topic="Titel", central_question="Warum?", prior_knowledge="",
                                 depth_request="Tief", focus_questions=[], excluded_topics=[])
        seen = []

        def claude(adapter, *args, **kwargs):
            seen.append((adapter.model, adapter.reasoning_effort))
            return proposal, {}

        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude):
            perform(self.root, {"action": "assistant", "message": "Hilfe", "text": {"provider": "claude_code"}})
        self.assertEqual(seen, [("claude-haiku-5-5", "xhigh")])
        QuotaFakes(self, codex=False)
        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", autospec=True, side_effect=claude), \
                patch("podcast_automate.studio_worker.CodexAdapter.structured", side_effect=AssertionError("codex is out")):
            perform(self.root, {"action": "assistant", "message": "Hilfe", "text": {"provider": "auto"}})
        self.assertEqual(len(seen), 2)
        choice = json.loads(sorted((self.root / "studio/assistant").glob("call_*/provider_choice.json"))[-1].read_text(encoding="utf-8"))
        self.assertEqual((choice["provider"], choice["mode"]), ("claude_code", "auto"))
        with patch("podcast_automate.studio_worker.run_research") as research:
            research.return_value.model_dump.return_value = {"status": "pending"}
            perform(self.root, {"action": "research", "text": {"provider": "auto"}})
            research.assert_called_once_with(self.root, backend="auto", model=None, reasoning_effort=None, plan_review="required")
            perform(self.root, {"action": "research", "text": {"provider": "openrouter", "model": "openai/gpt-6-astra"}})
            self.assertEqual(research.call_args.kwargs, {"backend": "auto", "plan_review": "required"})

    def test_job_detail_exposes_the_latest_provider_decision_and_switch(self):
        run = {"run_id": "run_test", "kind": "script", "status": "waiting_for_quota", "stages": {}}
        write_json(self.root / "studio/job.json", {"id": "saved", "status": "waiting_for_quota", "run": run})
        auto = {"provider": "auto", "prefer": "codex_cli", "candidates": {"codex_cli": {"model": "gpt-6-astra", "reasoning_effort": "xhigh"},
                "claude_code": {"model": "claude-opus-5", "reasoning_effort": "high"}}}
        write_json(self.root / "runs/run_test/script_request.json", {"text_generation": auto})
        write_json(self.root / "runs/run_test/calls/call_001/provider_choice.json", {"provider": "codex_cli", "mode": "auto"})
        write_json(self.root / "runs/run_test/calls/call_002/provider_choice.json", {
            "provider": "claude_code", "model": "claude-opus-5", "mode": "auto", "reason": "codex_exhausted_until x; claude_available",
            "snapshots": {"codex_cli": snapshot("codex_cli", available=False, resets_at="2026-09-22T20:31:18+00:00")}})
        write_json(self.root / "runs/run_test/calls/call_002/provider_switch.json", {"from": "codex_cli", "to": "claude_code", "error_code": "quota_exhausted", "message": "m"})
        detail = json.loads(self.request("/api/projects/example")[1])
        choice = detail["job"]["provider_choice"]
        self.assertEqual((choice["call"], choice["provider"], choice["switch"]["from"]), ("call_002", "claude_code", "codex_cli"))
        self.assertEqual(choice["snapshots"]["codex_cli"]["resets_at"], "2026-09-22T20:31:18+00:00")
        self.assertEqual(detail["job"]["text_generation"]["provider"], "auto")
        boot = json.loads(self.request("/api/bootstrap")[1])
        self.assertEqual(boot["text_defaults"]["provider"], "auto")
        self.assertTrue(boot["capabilities"]["subscription_auto"])
        self.assertEqual(boot["text_catalog"]["auto_candidates"]["claude_code"]["model"], "claude-haiku-5-5")
        self.assertEqual(boot["text_catalog"]["effort_equivalents"]["xhigh"], "xhigh")
        self.assertEqual(detail["text"]["provider"], "codex_cli")
        self.assertEqual((detail["job"]["text_switchable"], detail["job"]["text_switch_choice"]), (True, "astra_first"))

    def test_a_claude_script_run_can_be_switched_to_claude_else_astra_from_the_studio(self):
        work = self.root / "runs/run_claude"
        manifest = RunManifest(run_id="run_claude", kind="script", project_hash="p", input_hash="a" * 64,
                               stages={"review": StageRecord(status="blocked")})
        write_yaml(work / "run_manifest.yaml", manifest.model_dump(mode="json"))
        claude = {"provider": "claude_code", "model": "claude-opus-5-5", "reasoning_effort": "medium",
                  "adapter_version": "claude_code.v1"}
        write_json(work / "script_request.json", {"text_generation": claude})
        write_json(self.root / "studio/job.json", {"id": "saved", "status": "interrupted",
                                                   "run": manifest.model_dump(mode="json")})
        before = json.loads(self.request("/api/projects/example")[1])["job"]
        self.assertEqual((before["text_switchable"], before["text_switched"], before["text_switch_choice"]), (True, False, "claude"))
        status, body, _ = self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude"})
        self.assertEqual(status, 200, body)
        after = json.loads(self.request("/api/projects/example")[1])["job"]
        self.assertEqual((after["text_switched"], after["text_switch_choice"]), (True, "claude_first"))
        self.assertEqual(after["text_generation"]["prefer"], "claude_code")
        self.assertEqual(after["text_generation"]["candidates"]["codex_cli"], {"model": "gpt-6.3-astra", "reasoning_effort": "xhigh"})
        # Claude continues with the catalog default, Haiku 5.5 at xhigh (D-166), not the run's Opus 5.5 at medium.
        self.assertEqual(after["text_generation"]["candidates"]["claude_code"],
                         {"model": "claude-haiku-5-5", "reasoning_effort": "xhigh"})
        self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude", "choice": "astra_first"})
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["job"]["text_generation"]["prefer"], "codex_cli")
        for wrong in ({"choice": "gemini"}, {"choice": "openrouter", "model": "not/listed"}):
            status, _, _ = self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude", **wrong})
            self.assertEqual(status, 400, wrong)
        self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude", "choice": "claude"})
        opus = json.loads(self.request("/api/projects/example")[1])["job"]
        self.assertEqual((opus["text_switched"], opus["text_generation"]["model"], opus["text_generation"]["reasoning_effort"]),
                         (True, "claude-haiku-5-5", "xhigh"))
        # D-170: "Nur Claude" may name its model, which works at its preset's level (Orlagau, 2026-10-08).
        self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude", "choice": "claude",
                                                       "model": "claude-sonnet-5-6"})
        sonnet = json.loads(self.request("/api/projects/example")[1])["job"]
        self.assertEqual((sonnet["text_switch_choice"], sonnet["text_generation"]["model"], sonnet["text_generation"]["reasoning_effort"]),
                         ("claude", "claude-sonnet-5-6", "high"))
        status, _, _ = self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude",
                                                                      "choice": "claude", "model": "claude-unknown"})
        self.assertEqual(status, 400, "only a listed Claude model")
        # Choosing what the run started with removes the receipt: a run that started on the default.
        claude = {**claude, "model": "claude-haiku-5-5", "reasoning_effort": "xhigh"}
        write_json(work / "script_request.json", {"text_generation": claude})
        self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude", "choice": "claude"})
        back = json.loads(self.request("/api/projects/example")[1])["job"]
        self.assertEqual((back["text_switched"], (work / "text_switch.json").exists()), (False, False))
        self.request("/api/projects/example/approve", {"kind": "text_switch", "run_id": "run_claude", "choice": "claude_first"})
        self.assertEqual(json.loads((work / "script_request.json").read_text(encoding="utf-8"))["text_generation"], claude)
        # A receipt for other inputs does not switch the run.
        receipt = json.loads((work / "text_switch.json").read_text(encoding="utf-8"))
        write_json(work / "text_switch.json", {**receipt, "input_hash": "b" * 64})
        stale = json.loads(self.request("/api/projects/example")[1])["job"]
        self.assertEqual((stale["text_switched"], stale["text_generation"]), (False, claude))


if __name__ == "__main__":
    unittest.main()
