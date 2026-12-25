"""Hermes plugin template. The kit's tools directory must be on the Python path."""

import logging
import os
from functools import partial


def register(ctx):
    if not os.environ.get("APK_LOG_DIR"):
        return
    try:
        from apk_observe import Journal, hermes
        log = Journal.enabled()
    except Exception:
        logging.warning("Permission observer disabled. Check the kit path and local settings.")
        return

    def observe(hook, **data):
        try:
            hermes(log, hook, data)
        except Exception:
            logging.warning("Permission observation skipped.")
        # Return no directive even on a storage or schema error.

    for name in ("pre_approval_request", "post_approval_response", "on_tool_start", "post_tool_call"):
        ctx.register_hook(name, partial(observe, name))
