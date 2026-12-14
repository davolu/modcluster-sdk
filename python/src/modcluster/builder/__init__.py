"""The Next.js App Builder: build a full Next.js + Prisma + SQLite app from a plain-English prompt on your own machine.

    import modcluster as mc
    report = mc.ModCluster(mode="local").build_app("A todo app with due dates", "./todo-app")
"""
from __future__ import annotations

from .errors import BuildError
from .pipeline import BUILDER_MODELS, STEP_LABELS, build_app

__all__ = ["BUILDER_MODELS", "STEP_LABELS", "BuildError", "build_app"]
