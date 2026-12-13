"""Workflow registry: run.workflow -> module exposing HANDLERS, advance()."""
from __future__ import annotations

import importlib

REGISTRY = {"science_content": "aico.workflow", "video_short": "aico.video.workflow"}


def module_for(name: str):
    return importlib.import_module(REGISTRY[name])
