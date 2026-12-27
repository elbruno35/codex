"""Journaux de l'app et du TA dans $SPLUNK_HOME/var/log/splunk (indexés dans _internal), avec rotation.

La taille maximale d'un fichier et le nombre de fichiers conservés se règlent dans l'écran d'administration
(app : codex_settings.conf [logging] ; TA : codex_collector.conf [logging]).
"""
import logging
import logging.handlers
import os

_LOGGERS = {}


def get(name, splunk_home, max_size_mb=10, backup_count=5, level="INFO", fmt=None):
    """Logger « name » écrivant dans var/log/splunk/<name>.log, rotation par taille."""
    try:
        size = max(1, int(float(max_size_mb))) * 1024 * 1024
    except (TypeError, ValueError):
        size = 10 * 1024 * 1024
    try:
        count = max(1, int(backup_count))
    except (TypeError, ValueError):
        count = 5
    key = (name, size, count, fmt)
    if key in _LOGGERS:
        return _LOGGERS[key]
    logger = logging.getLogger("codex." + name)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    d = os.path.join(splunk_home, "var", "log", "splunk")
    try:
        os.makedirs(d, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(os.path.join(d, name + ".log"), maxBytes=size,
                                                 backupCount=count, encoding="utf-8")
    except OSError:
        h = logging.StreamHandler()  # dossier non inscriptible (tests) : sortie d'erreur
    h.setFormatter(logging.Formatter(fmt or "%(asctime)s %(levelname)s %(name)s - %(message)s"))
    logger.addHandler(h)
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    logger.propagate = False
    _LOGGERS[key] = logger
    return logger
