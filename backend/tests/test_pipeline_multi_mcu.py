"""Full LangGraph run for a non-RP2040 target with a scripted LLM.

Exercises the real graph, schema validators, SVD address resolution, diagram
rendering and the build -> code repair loop — only the model responses and the
compiler are canned, so a regression in MCU plumbing (e.g. the target
ContextVar not reaching a node) fails here without an API key or toolchain.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from app.agents import (
    clock_configurator,
    code_composer,
    peripheral_configurator,
    pinout_resolver,
    requirements_parser,
    supervisor,
    wokwi_diagram_generator,
)
from app.build.compiler import BuildResult
from app.graph import pipeline
from app.graph.event_bus import EventBus, set_bus
from app.graph.pipeline import MAX_CODE_RETRIES, run_pipeline
from app.knowledge.graph import current_mcu
from app.mcu import get_profile, profile as profile_module

STM32 = "stm32f103"
STM32_I2C1_CCR = 0x4000541C

_RESPONSES: dict[str, dict[str, Any]] = {
    "RunPlan": {
        "features": [{"id": "i2c-bme280-0", "peripheral_family": "I2C", "device_name": "BME280", "intent": "Read BME280"}],
        "rationale": "one sensor",
    },
    "Requirements": {"peripheral_type": "I2C", "device_name": "BME280", "device_address": "0x76", "description": "Read BME280"},
    "PinAssignmentList": {
        "assignments": [
            {"pin_number": 22, "function": "I2C_SCL", "peripheral_instance": "I2C1", "label": "SCL", "wire_color": "#4a7fd9"},
            {"pin_number": 23, "function": "I2C_SDA", "peripheral_instance": "I2C1", "label": "SDA", "wire_color": "#e6c84a"},
        ]
    },
    "RegisterWriteList": {
        "writes": [
            {"peripheral": "I2C1", "register": "CCR", "field_name": "CCR", "value": 30,
             "bit_offset": 0, "bit_width": 1, "human_explanation": "400 kHz"},
        ]
    },
    "DiagramOutput": {
        "wires": [
            {"from_component": "bluepill", "from_pin": "PB7", "to_component": "bme280", "to_pin": "SDA"},
            {"from_component": "bluepill", "from_pin": "PB6", "to_component": "bme280", "to_pin": "SCL"},
        ]
    },
    "ClockConfigList": {"clocks": get_profile(STM32).clock_hint.rows},
    "MultiFileProject": {
        "files": [
            {"path": "main.c", "content": '#include "stm32f1xx.h"\nint main(void) { for (;;) {} }\n'},
            {"path": "CMakeLists.txt", "content": "add_executable(firmware main.c)\n"},
        ]
    },
}


class _ScriptedLLM:
    def __init__(self, prompts: list[tuple[str, str]], schema: type | None = None) -> None:
        self.prompts = prompts
        self.schema = schema

    def with_structured_output(self, schema: type, **_: Any) -> _ScriptedLLM:
        return _ScriptedLLM(self.prompts, schema)

    async def ainvoke(self, messages: list) -> Any:
        assert self.schema is not None
        # Every node must see the run's target MCU, or validators resolve against the wrong SVD.
        assert current_mcu() == STM32, f"{self.schema.__name__} ran with target {current_mcu()}"
        self.prompts.append((self.schema.__name__, messages[0].content))
        reply = _RESPONSES[self.schema.__name__]
        # A list scripts successive calls, e.g. a rejected reply followed by its repair.
        return self.schema.model_validate(reply.pop(0) if isinstance(reply, list) else reply)


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    prompts: list[tuple[str, str]] = []
    grounding_queries: list[tuple[str, str]] = []

    def fake_llm(*_: Any, **__: Any) -> _ScriptedLLM:
        return _ScriptedLLM(prompts)

    def fake_grounding(query: str, mcu: str) -> str:
        grounding_queries.append((mcu, query))
        return f"# Retrieved {mcu.upper()} documentation\n[1] vendor_docs/{mcu}.md § I2C pin mux"

    for module in (supervisor, pinout_resolver, peripheral_configurator, clock_configurator, code_composer):
        monkeypatch.setattr(module, "sonnet", fake_llm)
    monkeypatch.setattr(wokwi_diagram_generator, "haiku", fake_llm)
    monkeypatch.setattr(requirements_parser, "build_parser", lambda: fake_llm().with_structured_output(
        requirements_parser.Requirements))
    monkeypatch.setattr(profile_module, "grounding_context", fake_grounding)
    return {"prompts": prompts, "grounding": grounding_queries}


COMPILER_ERROR = "main.c:1:10: error: 'I2C1' undeclared"


def _script_builds(monkeypatch: pytest.MonkeyPatch, outcomes: list[bool]) -> list[list[str]]:
    """Replace the STM32 compiler with one that returns ``outcomes`` in order; records each build's files."""
    built: list[list[str]] = []

    async def fake_build(files: list) -> BuildResult:
        built.append([f.path for f in files])
        ok = outcomes[len(built) - 1]
        return BuildResult(success=ok, stdout="[100%] Built target firmware" if ok else COMPILER_ERROR, uf2_path=None)

    profile = dataclasses.replace(get_profile(STM32), build_firmware=fake_build)
    monkeypatch.setattr(pipeline, "_profile", lambda: profile)
    return built


async def test_stm32_run_end_to_end(scripted: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _script_builds(monkeypatch, [True])
    bus = EventBus()
    set_bus(bus)
    state = await run_pipeline("Read a BME280 over I2C", "stm32-e2e", target_mcu=STM32)
    bus.close()
    events = [ev async for ev in bus.aiter()]

    assert state.target_mcu == STM32
    assert [p.pin_name for p in state.pin_assignments] == ["PB6", "PB7"]
    assert state.register_writes[0].address == STM32_I2C1_CCR
    assert {c.clock_domain for c in state.clock_configs} >= {"HSE", "PLL", "SYSCLK"}
    assert state.wokwi_diagram["parts"][0]["type"] == "board-stm32-bluepill"
    assert state.generated_code.startswith('#include "stm32f1xx.h"')
    assert state.build_success
    assert state.code_retries == 0
    assert state.simulate_log == "[sim] No compiled Blue Pill image — simulation skipped."
    assert state.pipeline_complete

    grounded_agents = {name for name, prompt in scripted["prompts"] if "Retrieved STM32F103 documentation" in prompt}
    print(f"grounded agents: {sorted(grounded_agents)}")
    assert grounded_agents == {"PinAssignmentList", "RegisterWriteList", "ClockConfigList", "MultiFileProject"}
    assert all(mcu == STM32 for mcu, _ in scripted["grounding"])
    for name, prompt in scripted["prompts"]:
        assert "RP2040" not in prompt and "pico-sdk" not in prompt, f"{name} prompt leaks RP2040 context"

    pin_events = [e for e in events if e["type"] == "assign_pin"]
    assert [e["pin_name"] for e in pin_events] == ["PB6", "PB7"]
    reasoning = " ".join(e["delta"] for e in events if e["type"] == "agent_reasoning")
    assert "STM32F103" in reasoning and "RP2040" not in reasoning


async def test_build_failure_repairs_with_compiler_errors(scripted: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    built = _script_builds(monkeypatch, [False, False, True])
    state = await run_pipeline("Read a BME280 over I2C", "stm32-repair", target_mcu=STM32)

    assert state.build_success
    assert len(built) == 3
    assert state.code_retries == 2
    code_prompts = [prompt for name, prompt in scripted["prompts"] if name == "MultiFileProject"]
    assert "Previous attempt" not in code_prompts[0]
    for repair_prompt in code_prompts[1:]:
        assert COMPILER_ERROR in repair_prompt
        assert "--- main.c ---" in repair_prompt


async def test_repair_loop_stops_after_max_retries(scripted: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    built = _script_builds(monkeypatch, [False] * (MAX_CODE_RETRIES + 1))
    state = await run_pipeline("Read a BME280 over I2C", "stm32-give-up", target_mcu=STM32)

    assert not state.build_success
    assert len(built) == MAX_CODE_RETRIES + 1
    assert state.code_retries == MAX_CODE_RETRIES
    assert state.pipeline_complete


async def test_register_write_outside_svd_gets_one_repair_round(scripted: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _script_builds(monkeypatch, [True])
    good = _RESPONSES["RegisterWriteList"]
    bad = {"writes": [{**good["writes"][0], "field_name": "NOT_A_FIELD"}]}
    monkeypatch.setitem(_RESPONSES, "RegisterWriteList", [bad, good])

    state = await run_pipeline("Read a BME280 over I2C", "stm32-svd-repair", target_mcu=STM32)

    assert state.register_writes[0].address == STM32_I2C1_CCR
    assert sum(name == "RegisterWriteList" for name, _ in scripted["prompts"]) == 2
