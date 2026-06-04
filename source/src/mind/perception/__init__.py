"""Perception processors (autonomy phase 9).

Host-only low-risk modalities feeding ``SignalWindow``. Each processor is
a pure object with a ``scan_once`` method — no threads, no daemons. The
caller (background_step / scheduler) decides cadence.

Available processors:
    file_watch — polls configured directories for mtime changes.
"""
