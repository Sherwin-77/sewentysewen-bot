from pathlib import Path
import logging
import logging.config

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "logger.conf"

_configured = False


def setup_logging(config_path: str | Path | None = None, *, force: bool = False) -> None:
    """Configure application logging from the INI config file once."""
    global _configured
    if _configured and not force:
        return

    path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Logging configuration file not found: {path}")

    # Keep loggers created during earlier imports (e.g. discord.*) enabled.
    logging.config.fileConfig(path, disable_existing_loggers=False)
    _configured = True


def get_logger(name: str | None = None, *, level: int | None = None) -> logging.Logger:
    """Return a named logger sharing the configured root handlers."""
    if not _configured and not logging.getLogger().handlers and DEFAULT_CONFIG_PATH.is_file():
        setup_logging()

    logger = logging.getLogger(name)
    if level is not None:
        logger.setLevel(level)
    return logger
