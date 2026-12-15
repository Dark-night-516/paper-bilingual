"""Accept historical task overrides without silently resolving conflicting edits."""


def override_path(job, stem):
    current = job / f"{stem}.agent.json"
    legacy = job / f"{stem}.codex.json"
    if current.is_symlink() or legacy.is_symlink():
        raise ValueError("修正记录不能是符号链接。")
    if current.exists() and legacy.exists() and current.read_bytes() != legacy.read_bytes():
        raise ValueError(f"{stem} 的新旧修正记录冲突，请先核对。")
    return current if current.exists() else legacy
