"""Proxy check: do the raw register addresses a firmware hard-codes exist in the SVD?

This is a static proxy for "the firmware pokes a real register", not a
measurement of on-board failures. Only 8-digit hex literals in a memory region
the MCU's SVD maps peripherals into are considered address references; each is
valid when it is a peripheral base or register address (or one of the chip's
atomic-alias views of one).
"""

from __future__ import annotations

import re
from functools import lru_cache

from .loader import KNOWLEDGE_DIR, load_svd_peripherals

HEX_ADDRESS = re.compile(r"\b0[xX]([0-9A-Fa-f]{8})(?![0-9A-Fa-f])")
REGION_SHIFT = 24
# RP2040 maps every register four times: normal, XOR, SET and CLR aliases (datasheet §2.1.2).
ALIAS_OFFSETS: dict[str, tuple[int, ...]] = {"rp2040": (0x0000, 0x1000, 0x2000, 0x3000)}
NO_ALIASES = (0,)


@lru_cache(maxsize=8)
def _address_map(mcu: str) -> tuple[frozenset[int], frozenset[int]]:
    """(valid addresses, peripheral regions) for ``mcu``; region 0x00 is skipped as it is all masks."""
    peripherals = load_svd_peripherals(KNOWLEDGE_DIR / f"{mcu}.svd")
    bases = {pe.base_address for pe in peripherals.values()}
    registers = {reg.address for pe in peripherals.values() for reg in pe.registers.values()}
    aliases = ALIAS_OFFSETS.get(mcu, NO_ALIASES)
    valid = frozenset(addr + alias for addr in bases | registers for alias in aliases)
    regions = frozenset(base >> REGION_SHIFT for base in bases) - {0}
    return valid, regions


def referenced_addresses(source: str, mcu: str) -> list[int]:
    """Hex literals in ``source`` that fall in one of ``mcu``'s peripheral regions."""
    _, regions = _address_map(mcu)
    found = (int(m.group(1), 16) for m in HEX_ADDRESS.finditer(source))
    return sorted({addr for addr in found if addr >> REGION_SHIFT in regions})


def invalid_addresses(source: str, mcu: str) -> list[int]:
    valid, _ = _address_map(mcu)
    return [addr for addr in referenced_addresses(source, mcu) if addr not in valid]
