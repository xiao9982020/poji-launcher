"""Poji launcher backend package.

Layering (one-way):
    app.py (entry / compatibility facade / HTTP handler)
      -> poji.api (request handling helpers)
      -> poji.services (domain services)
      -> poji.core (config, storage, gateway, events, permissions, tools)

Core modules must not import services/api/app. Services must not import app.
"""
from __future__ import annotations

__all__ = ["__version__"]
__version__ = "0.2.0-dev"
