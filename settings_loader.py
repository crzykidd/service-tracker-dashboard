import logging
import os
import shutil

import yaml

# Directory holding settings.yml, the DB, logs, images and backups. Defaults to
# /config (the container mount). STD_CONFIG_DIR is a dev/test knob so the test
# suite can run against a temp dir; production leaves it unset.
CONFIG_DIR = os.environ.get("STD_CONFIG_DIR", "/config")
CONFIG_PATH = os.path.join(CONFIG_DIR, "settings.yml")
DEFAULT_TEMPLATE = "settings.example.yml"
EXAMPLE_DEST = os.path.join(CONFIG_DIR, "settings.example.yml")
# Configure logging
logger = logging.getLogger(__name__)


# Define the expected config keys and their types
VALID_KEYS = {
    "backup_path": str,
    "backup_days_to_keep": int,
    "api_token": str,
    "std_dozzle_url": str,
    "url_healthcheck_interval": int,
    "widget_background_reload": int,
    "user_session_length": int,
    "user_remember_days": int,
    "widget_value_retention_days": int,
    "register_field_ownership": str,
    "deleted_retention_days": int,
    "stale_after_minutes": int,
    "duplicate_stale_minutes": int,
    "health_check_timeout": int,
    "health_check_workers": int,
    "health_raw_hours": int,
    "health_history_days": int,
    "api_audit_retention_days": int,
    "tile_show_host": str,
    "dockerhub_username": str,
    "dockerhub_token": str,
}

# Keys whose values must never be written to logs in clear text.
SECRET_KEYS = {"api_token", "dockerhub_token"}

# Keys whose environment variable is not simply the upper-cased key name.
ENV_NAMES = {
    "dockerhub_username": "STD_DOCKERHUB_USERNAME",
    "dockerhub_token": "STD_DOCKERHUB_TOKEN",
}


def mask_value(key, value):
    """Return a log-safe rendering of a setting value (secrets become ***)."""
    if key in SECRET_KEYS and value:
        return "***"
    return value

DEFAULT_VALUES = {
    "backup_path": os.path.join(CONFIG_DIR, "backups"),
    "backup_days_to_keep": 7,
    "url_healthcheck_interval": 300,
    "widget_background_reload": 900,
    "user_session_length": 120,
    "user_remember_days": 30,
    "widget_value_retention_days": 30,
    "register_field_ownership": "user_wins",
    "deleted_retention_days": 30,
    "stale_after_minutes": 5,
    "duplicate_stale_minutes": 30,
    "health_check_timeout": 5,
    "health_check_workers": 8,
    "health_raw_hours": 24,
    "health_history_days": 7,
    "api_audit_retention_days": 90,
    "tile_show_host": "duplicates",
}

WIDGET_BACKGROUND_RELOAD_DEFAULT = DEFAULT_VALUES["widget_background_reload"]

VALID_TILE_SHOW_HOST = ("duplicates", "always", "never")
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def cast_value(expected_type, value):
    """Cast an ENV or settings.yml value to a key's declared type (ValueError if it can't).

    bool is parsed from words ("false" is False, not truthy); everything else uses the
    type's constructor, so a quoted "5" becomes 5."""
    if expected_type is bool:
        if isinstance(value, bool):
            return value
        word = str(value).strip().lower()
        if word in _TRUE:
            return True
        if word in _FALSE:
            return False
        raise ValueError(value)
    return expected_type(value)


def load_settings():
    file_config = {}

    # Always overwrite the example settings file for the user
    try:
        shutil.copy(DEFAULT_TEMPLATE, EXAMPLE_DEST)
        logger.debug(f"✅ Copied latest example settings to: {EXAMPLE_DEST}")
    except Exception as e:
        logger.warning(f"⚠️ Failed to copy example settings file: {e}")

    # Handle optional settings.yml
    if not os.path.exists(CONFIG_PATH):
        logger.warning("⚠️ No settings.yml found. Proceeding with ENV vars and defaults only.")
    else:
        with open(CONFIG_PATH, "r") as f:
            file_config = yaml.safe_load(f) or {}

    final_config = {}
    config_from_env = {}
    config_from_file = {}

    logger.debug("ENV settings:")
    for key, expected_type in VALID_KEYS.items():
        env_val = os.getenv(ENV_NAMES.get(key, key.upper()))
        if env_val is not None:
            try:
                final_config[key] = cast_value(expected_type, env_val)
                config_from_env[key] = final_config[key]
                logger.debug(f"  {key} = {mask_value(key, final_config[key])} (from ENV)")
            except ValueError:
                logger.warning(f"Invalid type for {key} from ENV. Expected {expected_type.__name__}")
        elif key in file_config:
            raw = file_config[key]
            try:
                final_config[key] = raw if raw is None else cast_value(expected_type, raw)
            except (ValueError, TypeError):
                logger.warning(
                    f"Invalid type for {key} in settings.yml. Expected {expected_type.__name__}; "
                    f"keeping the raw value")
                final_config[key] = raw
            config_from_file[key] = final_config[key]
        else:
            final_config[key] = DEFAULT_VALUES.get(key, None)
            logger.debug(f"  {key} = {mask_value(key, final_config[key])} (default fallback)")

    logger.debug("YAML settings:")
    for key, val in config_from_file.items():
        logger.debug(f"  {key} = {mask_value(key, val)} (from YAML)")

    logger.debug("Final settings set are:")
    for key, val in final_config.items():
        logger.debug(f"  {key} = {mask_value(key, val)}")

    # tile_show_host: lower-case + trim; an unknown value falls back to the default.
    raw_mode = final_config.get("tile_show_host")
    mode = str(raw_mode).strip().lower() if raw_mode is not None else ""
    if mode not in VALID_TILE_SHOW_HOST:
        logger.warning(
            f"Invalid tile_show_host={raw_mode!r}; expected one of "
            f"{', '.join(VALID_TILE_SHOW_HOST)}. Falling back to 'duplicates'."
        )
        mode = DEFAULT_VALUES["tile_show_host"]
    final_config["tile_show_host"] = mode

    # --- Derived settings ---
    final_config["display_tools"] = bool(final_config.get("std_dozzle_url"))
    logger.debug(f"display_tools = {final_config['display_tools']} (derived from std_dozzle_url)")

    return final_config, config_from_env, config_from_file

