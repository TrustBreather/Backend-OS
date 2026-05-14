"""
Jobs package managing workspace layout, atomic file logging, state verification, and retention pruning.
"""

from .artifacts import job_dir, artifacts_dir, save_artifact
from .manager import load_job_meta, append_event, append_stream_log, stream_log_path, events_path
from .context import update_job_context
