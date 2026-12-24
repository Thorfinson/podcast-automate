"""Explicit text-generation choices, independent of personal CLI configuration.

The model catalogs below are snapshots of provider offerings. ``CATALOG_VERIFIED_ON`` records
when they were last checked; ``pla doctor`` reports their age so stale entries are noticed.
"""
import re
from datetime import date

from .errors import AppError

CATALOG_VERIFIED_ON = date(2026, 12, 24)
CATALOG_STALE_DAYS = 90
DEFAULT_CODEX_MODEL = "gpt-6.3-astra"
DEFAULT_REASONING_EFFORT = "xhigh"
REASONING_EFFORTS = ("low", "medium", "high", "xhigh")
# These four effort levels are supported by each preset in the installed Codex catalog. GPT-6.3 Astra is the default
# since 2026-12-24 (the user's choice, D-291); it needs Codex 0.177.0 (codex.MODEL_MINIMUM_CLI) and a paid ChatGPT
# plan. GPT-6 Astra stays listed for runs that saved it.
CODEX_MODELS = {
    "gpt-6.3-astra": "GPT-6.3 Astra",
    "gpt-6-astra": "GPT-6 Astra",
    "gpt-5.6-sol": "GPT-5.6 Sol",
    "gpt-5.6-terra": "GPT-5.6 Terra",
    "gpt-5.6-luna": "GPT-5.6 Luna",
    "gpt-5.5": "GPT-5.5",
}
# Claude Code CLI 2.1.293 with a claude.ai subscription login, verified on 2026-10-07. Opus 5.5 and
# the level xhigh need CLI 2.1.280 or newer, Sonnet 5.5 needs 2.1.284, Haiku 5.5 needs 2.1.293
# (claude_code.MODEL_MINIMUM_CLI). Haiku 5.5 at xhigh is the default since 2026-10-07 (the user's choice, D-166);
# Sonnet 5.5 at high was before. Opus 5.6 and Sonnet 5.6 (CLI 2.1.354) took the presets of the 5.5 models on
# 2026-12-24 (D-291); Sonnet 5.5, Opus 5.5 and Opus 5 stay listed for runs that saved them.
DEFAULT_CLAUDE_MODEL = "claude-haiku-5-5"
DEFAULT_CLAUDE_EFFORT = "xhigh"
CLAUDE_MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-6": "Claude Sonnet 5.6",
                 "claude-opus-5-6": "Claude Opus 5.6", "claude-sonnet-5-5": "Claude Sonnet 5.5",
                 "claude-opus-5-5": "Claude Opus 5.5", "claude-opus-5": "Claude Opus 5"}
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Stages whose task needs less thought than the run's level: the placing of expression tags for Gemini's reading.
# Each call of these stages uses at most this level on a subscription; reviews and every repair keep the run's own
# (2026-09-29, after the review calls of Astra at xhigh took 7 to 10 minutes each; the listener readback, capped
# too, ended with the writing prompt, D-184). prompt_version's family names the stage; provider_choice.json records
# the run's level as ``run_effort``.
STAGE_EFFORT_CAPS = {"audio_expression": "medium"}
EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max")
# The levels an automatic choice may set for both subscriptions at once.
SHARED_EFFORTS = tuple(effort for effort in REASONING_EFFORTS if effort in CLAUDE_EFFORTS)
# Which Claude Code level carries the same intent as a Codex level. Shown in catalogs and
# documentation; never applied as a silent conversion of a saved choice.
EFFORT_EQUIVALENTS = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
SUBSCRIPTION_PROVIDERS = ("codex_cli", "claude_code")
# The subscription the automatic rule asks first; the other one takes over when its quota is out.
AUTO_PREFERENCE = "claude_code"
# ``claude_api`` is the Claude Code CLI on the user's own Anthropic API key (D-145): a provider of its own, so every
# rule written for the subscription ("claude_code") leaves a billed run alone. It is always a fixed choice, never
# part of ``auto``, and asks no quota.
TEXT_PROVIDERS = ("codex_cli", "claude_code", "openrouter", "claude_api", "auto")
# Providers that bill each call to the user's key; a run on one of them needs a money limit (D-146).
BILLED_TEXT_PROVIDERS = ("openrouter", "claude_api")
# Providers that run Claude Code and share its models, levels and CLI versions.
CLAUDE_PROVIDERS = ("claude_code", "claude_api")
# The user's choice of 2026-10-03, moved to the newest version of each model on 2026-12-24 (D-291) and verified
# against https://openrouter.ai/api/v1/models that day: each reports structured_outputs, response_format and
# reasoning_effort. A model that is no longer offered (GPT-6 Astra, Opus 5.5, Sonnet 5.5, Astra Pro, Claude Fable
# 5.1) keeps working in the runs and settings that saved it.
OPENROUTER_MODELS = {
    "openai/gpt-6.3-astra": "GPT-6.3 Astra",
    "anthropic/claude-opus-5.6": "Claude Opus 5.6",
    "anthropic/claude-sonnet-5.6": "Claude Sonnet 5.6",
    "deepseek/deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
}
OPENROUTER_EFFORTS = {model: (*REASONING_EFFORTS, "max") for model in OPENROUTER_MODELS}
OPENROUTER_EFFORTS["deepseek/deepseek-v4.1-flash"] = ("low", "high", "max")
TEXT_PRESETS = [
    {"id": "auto_subscriptions", "label": "Automatisch · Claude, sonst Codex", "provider": "auto",
     "model": None, "reasoning_effort": None},
    {"id": "auto_subscriptions_high", "label": "Automatisch · Claude, sonst Codex · high", "provider": "auto",
     "model": None, "reasoning_effort": "high"},
    {"id": "claude_haiku_sub", "label": "Haiku 5.5 · Claude-Abo · xhigh", "provider": "claude_code",
     "model": "claude-haiku-5-5", "reasoning_effort": "xhigh"},
    {"id": "claude_sonnet_sub", "label": "Sonnet 5.6 · Claude-Abo · high", "provider": "claude_code",
     "model": "claude-sonnet-5-6", "reasoning_effort": "high"},
    {"id": "claude_opus_sub", "label": "Opus 5.6 · Claude-Abo", "provider": "claude_code",
     "model": "claude-opus-5-6", "reasoning_effort": "xhigh"},
    {"id": "codex_astra", "label": "Astra 6.3 · Codex-Abo", "provider": "codex_cli",
     "model": "gpt-6.3-astra", "reasoning_effort": "xhigh"},
    # Billed to the user's own Anthropic key (D-145); Opus at high, since xhigh roughly doubles a billed run. Haiku 5.5
    # keeps xhigh: CLI 2.1.293 prices it at a twentieth of Sonnet 5.5 per token.
    {"id": "claude_haiku_api", "label": "Haiku 5.5 · xhigh · Anthropic-API-Key", "provider": "claude_api",
     "model": "claude-haiku-5-5", "reasoning_effort": "xhigh"},
    {"id": "claude_sonnet_api", "label": "Sonnet 5.6 · high · Anthropic-API-Key", "provider": "claude_api",
     "model": "claude-sonnet-5-6", "reasoning_effort": "high"},
    {"id": "claude_opus_api", "label": "Opus 5.6 · high · Anthropic-API-Key", "provider": "claude_api",
     "model": "claude-opus-5-6", "reasoning_effort": "high"},
    # The levels of the OpenRouter presets are the user's choice of 2026-10-03.
    {"id": "openrouter_astra", "label": "Astra 6.3 · xhigh · OpenRouter", "provider": "openrouter",
     "model": "openai/gpt-6.3-astra", "reasoning_effort": "xhigh"},
    {"id": "openrouter_opus", "label": "Opus 5.6 · medium · OpenRouter", "provider": "openrouter",
     "model": "anthropic/claude-opus-5.6", "reasoning_effort": "medium"},
    {"id": "openrouter_sonnet", "label": "Sonnet 5.6 · high · OpenRouter", "provider": "openrouter",
     "model": "anthropic/claude-sonnet-5.6", "reasoning_effort": "high"},
    {"id": "openrouter_deepseek", "label": "DeepSeek V4.1 Flash · max · OpenRouter", "provider": "openrouter",
     "model": "deepseek/deepseek-v4.1-flash", "reasoning_effort": "max"},
]


def catalog_age(today=None):
    """Days since the model catalogs were verified, and whether that exceeds the review interval."""
    days = ((today or date.today()) - CATALOG_VERIFIED_ON).days
    return {"verified_on": CATALOG_VERIFIED_ON.isoformat(), "age_days": days, "stale": days > CATALOG_STALE_DAYS}


def text_preset(preset_id):
    preset = next((row for row in TEXT_PRESETS if row["id"] == preset_id), None)
    if preset is None:
        raise AppError("Unbekannte Modellauswahl. Studio neu laden.", code="invalid_backend")
    return {key: preset[key] for key in ("provider", "model", "reasoning_effort")}


def preset_level(provider, model):
    """The level of the model's preset with this provider, else of its family's preset (Opus, Sonnet, Haiku), or
    None. A model a newer one replaced has no preset of its own, and a job switched to it keeps the family's level:
    Sonnet 5.5 stays at high instead of moving to the default xhigh (D-291)."""
    family = next((name for name in ("opus", "sonnet", "haiku") if f"claude-{name}-" in str(model)), None)
    rows = [row for row in TEXT_PRESETS if row["provider"] == provider and row["model"]]
    own = [row for row in rows if row["model"] == model]
    kin = [row for row in rows if family and f"claude-{family}-" in row["model"]]
    return next((row["reasoning_effort"] for row in own + kin), None)


def auto_candidates(codex_model=None, effort=None):
    """The two subscription configurations an automatic run may use, one per provider. ``effort`` is one level
    both providers know, applied to both; without it each keeps its catalog default."""
    return {"codex_cli": {"model": codex_model or DEFAULT_CODEX_MODEL, "reasoning_effort": effort or DEFAULT_REASONING_EFFORT},
            "claude_code": {"model": DEFAULT_CLAUDE_MODEL, "reasoning_effort": effort or DEFAULT_CLAUDE_EFFORT}}


def stage_effort(prompt_version, effort):
    """The level one call uses: the run's own, lowered to the cap of a stage STAGE_EFFORT_CAPS names. A call
    without an explicit level keeps the provider's default."""
    cap = STAGE_EFFORT_CAPS.get((prompt_version or "").split(".")[0])
    if cap is None or effort not in EFFORT_ORDER or EFFORT_ORDER.index(effort) <= EFFORT_ORDER.index(cap):
        return effort
    return cap


def provider_model(provider, model):
    """Use the namespace of the explicitly chosen provider; never downgrade Pro."""
    if provider == "openrouter" and model in {"gpt-6.3-astra", "gpt-6-astra", "gpt-6-astra-pro"}:
        return "openai/" + model
    if provider == "codex_cli" and model in {"openai/gpt-6.3-astra", "openai/gpt-6-astra"}:
        return model.removeprefix("openai/")
    if provider == "codex_cli" and model in {"gpt-6-astra-pro", "openai/gpt-6-astra-pro"}:
        raise AppError("Astra Pro bitte mit OpenRouter auswählen. Für das Codex-Abo steht Astra zur Verfügung.",
                       code="invalid_backend")
    if provider in CLAUDE_PROVIDERS:
        if model in {"opus", "claude-opus"}:
            return "claude-opus-5-6"
        if model in {"sonnet", "claude-sonnet"}:
            return "claude-sonnet-5-6"
        if model in {"haiku", "claude-haiku"}:
            return "claude-haiku-5-5"
        if model == "anthropic/claude-opus-5":
            return "claude-opus-5"
        if model and "/" in model:
            raise AppError("Für das Claude-Abo eine Claude-Modell-ID wie claude-opus-5-6 wählen; "
                           "OpenRouter-IDs gehören zur OpenRouter-Auswahl.", code="invalid_backend")
    if provider == "auto" and model is not None:
        raise AppError("Die automatische Abo-Wahl verwendet die Katalogstandards beider Anbieter. "
                       "Modell und Reasoning-Stufe nur für einen festen Anbieter angeben.", code="invalid_backend")
    return model


def validate_reasoning(effort, *, provider="codex_cli", model=None):
    if provider == "openrouter":
        allowed = OPENROUTER_EFFORTS.get(model, (*REASONING_EFFORTS, "max"))
    elif provider in CLAUDE_PROVIDERS:
        allowed = CLAUDE_EFFORTS
    elif provider == "auto":
        # One level for both subscriptions, so only a level both know.
        allowed = SHARED_EFFORTS
    else:
        allowed = REASONING_EFFORTS
    if effort is not None and effort not in allowed:
        raise AppError("Unterstützte Reasoning-Stufen für diese Auswahl: " + ", ".join(allowed) + ".", code="invalid_backend")
    return effort


def validate_model(model):
    if model is not None and (not isinstance(model, str) or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", model) or "://" in model):
        raise AppError("Eine gültige Textmodell-ID eingeben.", code="invalid_backend")
    return model
