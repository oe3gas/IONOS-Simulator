"""Factory for the channel engines of all profiles."""
from __future__ import annotations

from ..control.models import ChannelConfig
from .compat import CompatEngine
from .scientific import ScientificEngine


def create_engine(config: ChannelConfig):
    """Returns the engine that matches config.profile."""
    config.validate()
    if config.profile == "compatibility":
        return CompatEngine(config)
    return ScientificEngine(config)
