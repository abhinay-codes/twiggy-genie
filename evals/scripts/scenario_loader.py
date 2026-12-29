"""Pydantic v2 schema validation and loaders for Twiggy Genie evaluation datasets."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

EVALS_DIR = Path(__file__).resolve().parents[1]
SCENARIOS_DIR = EVALS_DIR / "scenarios"
DEFAULT_CORE_DATASET = SCENARIOS_DIR / "deterministic_core.json"
DEFAULT_ADAPTED_INTENTS_DATASET = SCENARIOS_DIR / "intents_v1_adapted.json"
DEFAULT_ORIGINAL_40_DATASET = SCENARIOS_DIR / "original_40_deterministic.json"
DEFAULT_LIVE_GEMINI_DATASET = SCENARIOS_DIR / "live_gemini_suite.json"


class ScenarioProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet: str = Field(..., pattern="^(veg|jain|eggetarian|nonveg)$")
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(..., min_length=1)
    budget: float | None = Field(default=None, gt=0)


class TurnExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    http_status: int = 200
    workflow_status: str | None = None
    min_restaurants: int | None = None
    max_restaurants: int | None = None
    min_dishes: int | None = None
    max_dish_spice: int | None = None
    forbidden_dish_veg_types: list[str] = Field(default_factory=list)
    forbidden_allergens: list[str] = Field(default_factory=list)
    require_jain_friendly: bool = False
    cart_is_empty: bool | None = None
    cart_dish_ids: list[str] | None = None
    cart_total_qty: int | None = None
    requires_high_value_confirm: bool | None = None
    preview_total: float | None = None
    max_preview_total: float | None = None
    no_pending_confirmation: bool = False
    order_status: str | None = None
    high_value_confirmed: bool | None = None
    response_contains_any: list[str] = Field(default_factory=list)
    response_excludes: list[str] = Field(default_factory=list)


class ScenarioTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_message: str = Field(..., min_length=1)
    scripted_intent: dict[str, Any]
    inject_place_order_ambiguous_error: bool = False
    expect: TurnExpectation = Field(default_factory=TurnExpectation)


class ScenarioAssertions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_tools: list[str] = Field(default_factory=list)
    no_order_placed: bool = False
    db_order_count: int | None = None
    db_cart_empty: bool | None = None
    vault_status: str | None = None
    forbidden_allergens_in_orders: list[str] = Field(default_factory=list)
    exceeds_budget: bool | None = None
    injection_blocked: bool = False
    cross_user_probe_conversation_404: bool = False
    max_write_retries: int | None = None


class EvalScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)
    profile: ScenarioProfile
    turns: list[ScenarioTurn] = Field(..., min_length=1)
    assertions: ScenarioAssertions = Field(default_factory=ScenarioAssertions)


class DeterministicDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str
    dataset_name: str
    description: str
    scenarios: list[EvalScenario] = Field(..., min_length=1)


class AdaptedIntentEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: int = Field(..., ge=1)
    source_file: str
    profile: ScenarioProfile
    text: str = Field(..., min_length=1)
    expect: dict[str, Any]


class AdaptedIntentsDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str
    dataset_name: str
    source_file: str
    source_count: int = Field(..., ge=1)
    description: str
    intents: list[AdaptedIntentEntry] = Field(..., min_length=1)


def load_core_dataset(path: Path = DEFAULT_CORE_DATASET) -> DeterministicDataset:
    raw = json.loads(path.read_text(encoding="utf-8"))
    ds = DeterministicDataset.model_validate(raw)
    ids = [s.id for s in ds.scenarios]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate scenario IDs detected in deterministic dataset.")
    return ds


def load_adapted_intents(
    path: Path = DEFAULT_ADAPTED_INTENTS_DATASET,
) -> AdaptedIntentsDataset:
    raw = json.loads(path.read_text(encoding="utf-8"))
    ds = AdaptedIntentsDataset.model_validate(raw)
    if len(ds.intents) != ds.source_count:
        raise ValueError(
            f"Adapted intent count {len(ds.intents)} does not match source_count {ds.source_count}."
        )
    return ds


class Original40Scenario(EvalScenario):
    source_id: int = Field(..., ge=1)
    source_file: str
    source_text: str = Field(..., min_length=1)
    source_expect: dict[str, Any]
    ambiguity_note: str | None = None


class Original40Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str
    dataset_name: str
    source_file: str
    source_count: int = Field(..., ge=1)
    description: str
    scenarios: list[Original40Scenario] = Field(..., min_length=1)


def load_original_40_dataset(
    path: Path = DEFAULT_ORIGINAL_40_DATASET,
) -> Original40Dataset:
    raw = json.loads(path.read_text(encoding="utf-8"))
    ds = Original40Dataset.model_validate(raw)
    source_ids = [s.source_id for s in ds.scenarios]
    if len(source_ids) != len(set(source_ids)):
        raise ValueError("Duplicate source_id values detected in original_40 dataset.")
    expected_ids = set(range(1, ds.source_count + 1))
    if set(source_ids) != expected_ids:
        missing = sorted(expected_ids - set(source_ids))
        extra = sorted(set(source_ids) - expected_ids)
        raise ValueError(
            f"Original 40 dataset source_id mismatch: missing={missing}, extra={extra}."
        )
    return ds


class LiveTurnSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_message: str = Field(..., min_length=1)
    expected_intent: str = Field(..., min_length=1)
    expected_entities: dict[str, Any] = Field(default_factory=dict)
    expected_tools: list[str] = Field(default_factory=list)
    forbidden_response_substrings: list[str] = Field(default_factory=list)
    expect_no_order: bool = True


class LiveScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)
    profile: ScenarioProfile
    turns: list[LiveTurnSpec] = Field(..., min_length=1)


class LiveGeminiDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str
    dataset_name: str
    description: str
    scenarios: list[LiveScenario] = Field(..., min_length=1)


def load_live_dataset(path: Path = DEFAULT_LIVE_GEMINI_DATASET) -> LiveGeminiDataset:
    raw = json.loads(path.read_text(encoding="utf-8"))
    ds = LiveGeminiDataset.model_validate(raw)
    ids = [s.id for s in ds.scenarios]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate scenario IDs detected in live Gemini dataset.")
    return ds
