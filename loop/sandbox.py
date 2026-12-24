"""Keep what an agent or its tests run away from the owner's credentials and files.

With bubblewrap (`sandbox = "auto"`, the default): the whole file system is read-only except the working copy, a private
/tmp and the folders listed in `writable`; SSH keys, gh and git credentials and the session keyring are hidden. In every
mode the GitHub and SSH variables are removed from the environment and git reads an empty global configuration. The
network stays up: the agent has to reach its model."""
import os
import shutil
import tempfile
from pathlib import Path

SECRET_FOLDERS = ("~/.ssh", "~/.config/gh", "~/.local/share/keyrings", "~/.password-store", "~/.gnupg")
SECRET_FILES = ("~/.git-credentials", "~/.netrc", "~/.config/git/credentials",
                "/run/docker.sock", "/run/podman/podman.sock")
DROPPED = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "SSH_AUTH_SOCK",
           "SSH_ASKPASS", "GIT_ASKPASS", "DBUS_SESSION_BUS_ADDRESS", "TMUX")


class Unavailable(RuntimeError):
    pass


def environment(extra_dropped=()):
    env = {k: v for k, v in os.environ.items()
           if k not in (*DROPPED, *extra_dropped) and not k.startswith(("ISSUE_TRIAGE_ALLOW_", "DASH_"))}
    empty = Path(tempfile.gettempdir()) / f"issue-triage-no-credentials-{os.getuid()}"
    empty.mkdir(mode=0o700, exist_ok=True)
    config = empty / "gitconfig"
    if not config.exists():
        config.write_text("[user]\n\tname = issue-triage agent\n\temail = agent@localhost\n")
    env.update(GH_CONFIG_DIR=str(empty), GIT_CONFIG_GLOBAL=str(config), GIT_TERMINAL_PROMPT="0")
    return env


def wrapper(mode, work, writable=(), read_only_work=False):
    """Command prefix. mode: "auto" (bubblewrap, refuse without it) or "none" (the owner's own isolation)."""
    if mode == "none":
        return []
    if mode != "auto":
        raise Unavailable(f'unknown sandbox "{mode}": use "auto" or "none"')
    if not shutil.which("bwrap"):
        raise Unavailable('bubblewrap (bwrap) is not installed; set sandbox = "none" only if the command isolates itself')
    out = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--die-with-parent"]
    # the home is read-only: package managers keep their caches in the private /tmp
    for variable in ("XDG_CACHE_HOME", "UV_CACHE_DIR", "npm_config_cache"):
        out += ["--setenv", variable, f"/tmp/cache/{variable.lower()}"]
    for folder in writable:
        path = os.path.expanduser(folder)
        if os.path.isdir(path):
            out += ["--bind", path, path]
    # a shared clone borrows the objects of its source, which may live under the hidden /tmp
    try:
        for folder in Path(work, ".git", "objects", "info", "alternates").read_text().split():
            out += ["--ro-bind", folder, folder]
    except OSError:
        pass
    out += ["--ro-bind" if read_only_work else "--bind", work, work]
    for folder in (*SECRET_FOLDERS, os.environ.get("XDG_RUNTIME_DIR") or ""):
        path = os.path.expanduser(folder)
        if folder and os.path.isdir(path):
            out += ["--tmpfs", path]
    for file in SECRET_FILES:
        path = os.path.expanduser(file)
        if os.path.exists(path):
            out += ["--ro-bind", "/dev/null", os.path.realpath(path)]
    empty = Path(tempfile.gettempdir()) / f"issue-triage-no-credentials-{os.getuid()}"
    return out + ["--ro-bind", str(empty), str(empty), "--chdir", work]
