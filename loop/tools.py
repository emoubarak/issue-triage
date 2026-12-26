"""Optional external tool integrations for the fix loop:
1. Code graph (`graphify`): injects architectural context (neighbors, callers, coupled files) into the fix brief when
   `<repo>/graphify-out/graph.json` is present.
2. UI / visual verification (`shots` / custom `ui_check_cmd`): runs headless layout/console checks when a diff touches
   frontend files and the repository defines `ui_url` or `ui_check_cmd`.
3. Staging browser verification (`browser-agents` / Jev): read-only check on a configured `staging_url` using the
   project's linked browser profile (`ui.agents[repo]` in choices_file or `browser_profile` in repo config).

All integrations are strictly optional, read-only toward external systems, and degrade silently when not configured.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

from loop import settings

UI_FILE = re.compile(r"\.(html?|css|scss|less|js|mjs|jsx|ts|tsx|vue|svelte)$", re.I)


def has_graphify(repo_dir):
    return bool(repo_dir) and (Path(repo_dir) / "graphify-out" / "graph.json").is_file()


def graph_context(repo_dir, title, files=(), max_chars=3500):
    """Query the repository's graphify knowledge graph for the issue title and cited files. Returns "" if absent."""
    if not has_graphify(repo_dir):
        return ""
    exe = shutil.which("graphify") or str(Path.home() / ".local/bin/graphify")
    if not Path(exe).exists():
        return ""
    graph = str(Path(repo_dir) / "graphify-out" / "graph.json")
    chunks = []
    # Try `graphify query` first, then `graphify explain` on up to 2 cited files/stems
    try:
        r = subprocess.run([exe, "query", title[:160], "--graph", graph],
                           cwd=repo_dir, capture_output=True, text=True, timeout=15)
        if r.returncode == 0 and r.stdout.strip():
            chunks.append(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    for f in list(files or ())[:2]:
        stem = Path(f).stem
        if not stem:
            continue
        try:
            r = subprocess.run([exe, "explain", stem, "--graph", graph],
                               cwd=repo_dir, capture_output=True, text=True, timeout=15)
            if r.returncode == 0 and r.stdout.strip():
                chunks.append(r.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    text = "\n\n".join(chunks).strip()
    return text[:max_chars]


def ui_config(repo, cfg=None):
    """(ui_check_cmd, ui_url) from choices_file override or repo config."""
    ov = settings.repo_override(repo)
    cmd = (ov.get("ui_check_cmd") or (cfg or {}).get("ui_check_cmd") or "").strip()
    url = (ov.get("ui_url") or (cfg or {}).get("ui_url") or "").strip()
    return cmd, url


def touches_ui(files):
    return any(UI_FILE.search(f or "") for f in (files or ()))


def ui_verify(repo, repo_dir, cfg, touched_files):
    """Run UI/layout/console verification when frontend files changed and a UI check is configured.
    Returns {"ran": bool, "ok": bool, "detail": str, "output": str}."""
    if not touches_ui(touched_files):
        return {"ran": False, "ok": True, "detail": "no frontend files touched", "output": ""}
    cmd, url = ui_config(repo, cfg)
    if not cmd and not url:
        return {"ran": False, "ok": True, "detail": "no UI check configured", "output": ""}
    if cmd:
        try:
            r = subprocess.run(cmd, shell=True, cwd=repo_dir, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as ex:
            return {"ran": True, "ok": False, "detail": f"UI check error: {ex}", "output": ""}
        out = (r.stdout + "\n" + r.stderr).strip()
        return {"ran": True, "ok": r.returncode == 0,
                "detail": "UI check passed" if r.returncode == 0 else f"UI check failed (code {r.returncode})",
                "output": out[-1500:]}
    shots = shutil.which("shots") or str(Path.home() / ".local/bin/shots")
    if not Path(shots).exists():
        return {"ran": False, "ok": True, "detail": "shots tool not installed", "output": ""}
    try:
        r = subprocess.run([shots, url, "--widths", "1440,390", "--no-shot", "--wait", "2"],
                           cwd=repo_dir, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as ex:
        return {"ran": True, "ok": False, "detail": f"shots error: {ex}", "output": ""}
    out = (r.stdout + "\n" + r.stderr).strip()
    has_err = bool(re.search(r"console error|uncaught|pageerror|overflow", out, re.I))
    ok = r.returncode == 0 and not has_err
    return {"ran": True, "ok": ok,
            "detail": f"shots 1440/390 {'passed' if ok else 'reported errors'} on {url}",
            "output": out[-1500:]}


def browser_profile(repo, cfg=None):
    """Profile linked to `repo` in AgentDesk (`ui.agents[repo]`, format 'instance:profile') or repo config."""
    ov = settings.repo_override(repo)
    explicit = (ov.get("browser_profile") or (cfg or {}).get("browser_profile") or "").strip()
    if explicit:
        return explicit
    agents = settings._choices().get("agents") or {}
    if isinstance(agents, dict):
        low = repo.lower()
        for k, v in agents.items():
            if k.lower() == low and isinstance(v, str) and v.strip():
                return v.split(":", 1)[-1].strip()
    return ""


def staging_url(repo, cfg=None):
    ov = settings.repo_override(repo)
    return (ov.get("staging_url") or (cfg or {}).get("staging_url") or "").strip()


def staging_verify(repo, cfg, title):
    """Read-only check on a configured staging_url using browser-agents (`[loop.browser] admin_cmd`).
    Never runs without an explicit staging_url and profile, and never performs write actions."""
    url = staging_url(repo, cfg)
    prof = browser_profile(repo, cfg)
    admin = (settings.loop().get("browser") or {}).get("admin_cmd") or ""
    if not (url and prof and admin):
        return {"ran": False, "ok": True, "detail": "no staging browser check configured", "output": ""}
    exe = os.path.expanduser(admin)
    if not Path(exe).exists():
        return {"ran": False, "ok": True, "detail": f"browser admin not found: {admin}", "output": ""}
    try:
        add = subprocess.run([exe, "task", "add", prof, f"[issue-triage] {title[:80]}", "--quiet"],
                             capture_output=True, text=True, timeout=30)
        m = re.search(r"\b(\d+)\b", add.stdout or "")
        if add.returncode != 0 or not m:
            return {"ran": False, "ok": True, "detail": "could not create browser-agents task", "output": add.stderr[-300:]}
        tid = m.group(1)
        try:
            rd = subprocess.run([exe, "read", tid, url, "--text-chars", "1500"],
                                capture_output=True, text=True, timeout=90)
            out = (rd.stdout + "\n" + rd.stderr).strip()
            ok = rd.returncode == 0
            return {"ran": True, "ok": ok,
                    "detail": f"browser-agents ({prof}) read {url}: {'ok' if ok else 'failed'}",
                    "output": out[-1200:]}
        finally:
            subprocess.run([exe, "task", "set", tid, "termine"], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as ex:
        return {"ran": True, "ok": False, "detail": f"browser-agents error: {ex}", "output": ""}


def capabilities(repo, cfg=None):
    """Capabilities available for `repo` (shown as badges in AgentDesk)."""
    d = settings.clone_of(repo, cfg or {}) if cfg is not None else ""
    cmd, url = ui_config(repo, cfg)
    return {
        "graphify": has_graphify(d),
        "ui_check": bool(cmd or url),
        "browser_profile": browser_profile(repo, cfg),
        "staging_url": staging_url(repo, cfg),
    }
