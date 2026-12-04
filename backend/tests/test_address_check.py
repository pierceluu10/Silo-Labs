"""Register-address proxy: hard-coded addresses are checked against the SVD."""

from __future__ import annotations

from app.knowledge.address_check import invalid_addresses, referenced_addresses

STM32_I2C1_CCR = 0x4000541C
RP2040_IO_BANK0_GPIO0_CTRL = 0x40014004
RP2040_SET_ALIAS = 0x2000


def test_real_stm32_register_and_base_are_valid() -> None:
    source = f"#define I2C1_CCR (*(volatile uint32_t *)0x{STM32_I2C1_CCR:08X}u)\n#define I2C1_BASE 0x40005400"
    assert referenced_addresses(source, "stm32f103") == [0x40005400, STM32_I2C1_CCR]
    assert invalid_addresses(source, "stm32f103") == []


def test_invented_stm32_address_is_invalid() -> None:
    assert invalid_addresses("*(volatile uint32_t *)0x40005499 = 1;", "stm32f103") == [0x40005499]


def test_masks_outside_peripheral_regions_are_ignored() -> None:
    assert referenced_addresses("x &= 0x0000FFFF; y |= 0x80000000; z = 0xFFFFFFFF;", "stm32f103") == []


def test_rp2040_atomic_set_alias_is_valid() -> None:
    alias = RP2040_IO_BANK0_GPIO0_CTRL + RP2040_SET_ALIAS
    assert invalid_addresses(f"hw_set = 0x{alias:08x};", "rp2040") == []
    assert invalid_addresses(f"hw_set = 0x{alias:08x};", "stm32f103") == [alias]
