"""Build wrapper: error extraction for the repair loop and a real STM32 cross-compile."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from app.build.compiler import MAX_ERROR_HINT_CHARS, build_stm32f103_firmware, compiler_errors
from app.schemas.state import GeneratedFile

STM32_CMSIS_PATH = os.environ.get("STM32_CMSIS_PATH", "/opt/stm32-cmsis")
needs_stm32_toolchain = pytest.mark.skipif(
    shutil.which("arm-none-eabi-gcc") is None or not Path(STM32_CMSIS_PATH, "cmsis_device_f1").exists(),
    reason="arm-none-eabi-gcc or STM32_CMSIS_PATH not installed",
)

BLINK = """#include "stm32f1xx.h"
int main(void) {
    RCC->APB2ENR |= RCC_APB2ENR_IOPCEN;
    GPIOC->CRH = (GPIOC->CRH & ~(0xFu << 20)) | (0x2u << 20);
    for (;;) { GPIOC->ODR ^= GPIO_ODR_ODR13; for (volatile int i = 0; i < 100000; i++) {} }
}
"""


def test_compiler_errors_keeps_errors_with_context_and_drops_noise() -> None:
    output = "\n".join(
        [
            "[ 50%] Building C object main.c.obj",
            "main.c: In function 'main':",
            "main.c:3:5: error: 'I2C9' undeclared (first use in this function)",
            "    3 |     I2C9->CR1 = 0;",
            "      |     ^~~~",
            "[ 75%] Linking C executable firmware.elf",
            "ld: main.c:(.text+0x8): undefined reference to `bme280_read'",
            "ninja: build stopped: subcommand failed.",
        ]
    )
    excerpt = compiler_errors(output)
    print(excerpt)
    assert "'I2C9' undeclared" in excerpt
    assert "I2C9->CR1 = 0;" in excerpt
    assert "undefined reference to `bme280_read'" in excerpt
    assert "Building C object" not in excerpt


def test_compiler_errors_is_bounded_and_falls_back_to_raw_output() -> None:
    assert len(compiler_errors("x: error: y\n" * 2000)) == MAX_ERROR_HINT_CHARS
    assert compiler_errors("CMake warning only") == "CMake warning only"


@needs_stm32_toolchain
async def test_stm32_build_compiles_cmsis_project(tmp_path: Path) -> None:
    files = [GeneratedFile(path="main.c", content=BLINK), GeneratedFile(path="CMakeLists.txt", content="add_executable(firmware main.c)")]
    result = await build_stm32f103_firmware(files, project_dir=tmp_path, cmsis_path=STM32_CMSIS_PATH)
    assert result.success, result.stdout[-2000:]
    assert result.elf_path and Path(result.elf_path).exists()
    assert (tmp_path / "build" / "firmware.bin").exists()


@needs_stm32_toolchain
async def test_stm32_build_reports_compile_errors(tmp_path: Path) -> None:
    broken = BLINK.replace("GPIOC->ODR", "GPIOZ->ODR")
    files = [GeneratedFile(path="main.c", content=broken), GeneratedFile(path="CMakeLists.txt", content="add_executable(firmware main.c)")]
    result = await build_stm32f103_firmware(files, project_dir=tmp_path, cmsis_path=STM32_CMSIS_PATH)
    assert not result.success
    assert "GPIOZ" in compiler_errors(result.stdout)
