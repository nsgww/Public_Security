"""Serialize concurrent SpaceMIT EP session calls across worker threads."""
from __future__ import annotations

import threading


SPACEMIT_RUN_LOCK = threading.RLock()


def run_session(session, inputs):
    providers = session.get_providers()
    if "SpaceMITExecutionProvider" in providers:
        with SPACEMIT_RUN_LOCK:
            return session.run(None, inputs)
    return session.run(None, inputs)
