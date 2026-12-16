def storage_environment(directory: str) -> dict[str, str]:
    """Keep test credentials, history, and caches out of the user's profile."""
    return dict(
        HOME=directory,
        USERPROFILE=directory,
        APPDATA=directory,
        LOCALAPPDATA=directory,
        XDG_CONFIG_HOME=directory,
        XDG_STATE_HOME=directory,
        XDG_CACHE_HOME=directory,
        EVE_TOOLS_CONFIG_DIR="",
    )
