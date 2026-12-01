"""Patches for compatibility between vnpy_okx and vnpy/vnpy_evo Exchange enums."""

from enum import Enum


def _patch_exchange_enum():
    """Add GLOBAL member to vnpy's Exchange enum if missing."""
    import vnpy.trader.constant as vnpy_const

    if hasattr(vnpy_const.Exchange, 'GLOBAL'):
        return

    old_exchange = vnpy_const.Exchange

    members = {}
    for m in old_exchange._member_map_:
        members[m] = old_exchange._member_map_[m].value
    members['GLOBAL'] = 'GLOBAL'

    PatchedExchange = Enum('Exchange', members, type=str)
    PatchedExchange.__module__ = old_exchange.__module__

    import sys
    vnpy_const.Exchange = PatchedExchange
    for mod_name in list(sys.modules.keys()):
        mod = sys.modules[mod_name]
        if (
            mod_name.startswith('vnpy.')
            and hasattr(mod, 'Exchange')
            and mod.Exchange is old_exchange
        ):
            mod.Exchange = PatchedExchange
    sys.modules['vnpy.trader.constant'].Exchange = PatchedExchange


def apply_patches():
    """Apply all compatibility patches."""
    _patch_exchange_enum()
