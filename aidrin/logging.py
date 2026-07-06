import logging
import os
import tempfile


def get_log_dir():
    """Return a writable directory for aidrin's log file.

    In shared installs (e.g. a venv under /opt used by multiple users),
    the package directory is typically only writable by whoever installed
    it, so fall back to a per-user directory instead of failing.
    """
    env_dir = os.environ.get("AIDRIN_LOG_DIR")
    candidates = [env_dir] if env_dir else []
    candidates.append(os.path.join(os.path.dirname(__file__), "data", "logs"))
    candidates.append(os.path.join(os.path.expanduser("~"), ".aidrin", "logs"))
    candidates.append(os.path.join(tempfile.gettempdir(), "aidrin", "logs"))

    for log_dir in candidates:
        try:
            os.makedirs(log_dir, exist_ok=True)
            test_path = os.path.join(log_dir, ".write_test")
            with open(test_path, "w"):
                pass
            os.remove(test_path)
            return log_dir
        except OSError:
            continue

    raise PermissionError("No writable directory found for aidrin logs")


# Initialize time log
def setup_logging():
    log_dir = get_log_dir()
    log_path = os.path.join(log_dir, "aidrin.log")
    open(log_path, "w").close()  # Clear the log file on startup
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
        datefmt="%H:%M.%S",
        handlers=[logging.FileHandler(log_path), logging.StreamHandler()],
    )
    # Suppress specific Celery loggers
    for name in [
        "celery.app.trace",
        "celery.worker.strategy",
        "kombu.transport.redis",
        "celery.worker.consumer",
        "celery.redirected",
    ]:
        logging.getLogger(name).setLevel(logging.WARNING)

    # Suppress werkzeug logs for POST and GET requests to declutter -- but keep start up messages
    class SuppressRequestsFilter(logging.Filter):
        def filter(self, record):
            return not ("GET" in record.getMessage() or "POST" in record.getMessage())

    werkzeug_logger = logging.getLogger("werkzeug")
    werkzeug_logger.setLevel(logging.INFO)
    werkzeug_logger.addFilter(SuppressRequestsFilter())
