import logging
import sys
from datetime import datetime
from pathlib import Path


def configure_run_logging(base_log_file: Path, parser_name: str) -> logging.Logger:
    started_at = datetime.now()
    timestamp = started_at.strftime("%Y%m%d_%H%M%S_%f")
    log_file = base_log_file.with_name(
        f"{base_log_file.stem}_{parser_name}_{timestamp}{base_log_file.suffix}"
    )
    log_file.parent.mkdir(parents=True, exist_ok=True)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.stream.write(
        f"Log file: {log_file.name} | Timestamp: "
        f"{started_at.isoformat(sep=' ', timespec='microseconds')}\n"
    )
    file_handler.flush()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), file_handler],
    )
    return logging.getLogger(parser_name)