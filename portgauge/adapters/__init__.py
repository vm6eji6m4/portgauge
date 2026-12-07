"""Adapter registry. Any language can be a source (front-end) or a target (back-end); the core asks for them by role and name.

source adapter: enumerate_source(cfg) -> (rows_by_table, report); call_function(source_root, file, qualname, inputs); lib_defaults(...)
target adapter: check(workspace, key, offline, target_dir) ; scan(scope, allow_path) ; run_pair(cfg, c, key, workspace, target_dir)
                target_file(workspace, key) ; file_sha(workspace, key) ; prepare_sandbox(...)   (see ADAPTER.md)
"""
import importlib

from ..core.db import PortGaugeError

_SOURCE = {"python": "portgauge.adapters.python_src"}
_TARGET = {"rust": "portgauge.adapters.rust_dst"}


def _get(table, role, lang):
    mod = table.get(lang)
    if not mod:
        raise PortGaugeError(f"no {role} adapter for language {lang!r} (available: {sorted(table)})", 2)
    return importlib.import_module(mod)


def source_adapter(lang):
    return _get(_SOURCE, "source", lang)


def target_adapter(lang):
    return _get(_TARGET, "target", lang)
