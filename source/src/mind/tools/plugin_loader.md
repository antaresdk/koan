# Plugin loader

`plugin_loader.py` loads plugin tools and instructions. `KoanBridge` restricts
tool dispatch to `ALLOWED_TOOLS` and the plugin namespace.

`KoanBridge.get_data_root()` returns the existing `ToolsManager.data_root`
directly. This infrastructure provider does not dispatch a tool or expand the
tool allowlist. The satellite exploration producer uses it only after a
confirmed successful knowledge save, when local outbox export is enabled.
Filesystem confinement and export failure diagnostics belong to
`satellite_graph_source.py`; a failed export does not undo the knowledge save.
