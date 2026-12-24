#!/usr/bin/env python3
"""Convert the folder of the French fork of this tool (boucle-etat.json, difficulte-*.jsonl, triage folders, reviews) into
the layout of this engine. The source is only read. Stop the old loop first.

    migrate_state.py OLD_RUNS_DIR [--repos depots.json] [--attempts AGENT_RESULTS_DIR] [--apply]

Without --apply it only says what it would write. Without it the loop would triage everything again and could open a
second pull request for a ticket that already has one.
"""
import argparse
import fcntl
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

STATUS = {"pr": "pr", "fusionne_doc": "merged_doc", "fusionne": "merged", "deja_ferme": "already_closed",
          "pr_fermee": "pr_closed", "son_go": "needs_go", "ferme_trie": "closed_triage", "rejete": "rejected",
          "erreur": "error", "changements": "changes", "abandonne": "abandoned"}
RECORD = {"raisons": "reasons", "pi": "agent", "modele": "model", "premier": "first", "modeles": "models",
          "pi_a_refaire": "rerun_agent", "changements": "changes", "branche": "branch", "nuits": "days",
          "apres": "after", "coupes_jour": "cuts", "coupes_le": "cuts_on", "passageres_jour": "transient_today",
          "quand": "when", "preuve": "proof", "relecture": "review", "relecture_modele": "review_model",
          "son_go": "go_reason", "tete_validee": "checked_head", "duree_min": "duration_min", "etape": "step",
          "passagere": "transient", "indispo": "unavailable", "retest": "retested", "base_rouge": "red_base",
          "fichiers": "files", "abandon_quand": "abandoned_at", "pr_abandonnee": "abandoned_pr", "fusion": "merged_at",
          "ferme_le": "closed_at", "raison": "reason", "score_fermeture": "close_score"}
EFFORT = {"titre": "title", "agent_local": "agent_ready", "difficulte": "difficulty",
          "lignes_estimees": "estimated_lines", "fichiers": "files", "estime_le": "estimated_at", "raison": "reason",
          "test_a_ecrire": "test_to_write", "test_a_ecrire_raison": "test_reason", "bloquants": "blockers",
          "consigne": "instructions", "modele": "model", "lines_estimees": "estimated_lines", "fichies": "files", "repris": "reused"}
TRIAGE = {"titre": "title", "modele": "model", "fermable": "closable", "contre": "counter", "secondes": "seconds",
          "erreur": "error", "passagere": "transient"}
VERDICT = {"fait": "done", "partiel": "partial", "pas_commence": "not_started", "obsolete": "obsolete",
           "doublon": "duplicate", "flou": "unclear"}
VERDICT_KEYS = {"score_fermeture": "close_score", "preuves": "evidence", "raison": "reason", "reste": "remaining"}
REVIEW = {"fusionner": "merge", "changements": "changes", "humain": "human", "abandonner": "abandon", "son GO": "needs_go"}
ANSWER = {"resume": "summary", "raisons": "reasons", "changements": "changes", "envoi_reel": "real_send",
          "envoi_detail": "send_detail"}
REPO = {"fusion_manuelle": "manual_merge", "ajoute_le": "added"}


def renamed(d, table):
    return {table.get(k, k): v for k, v in d.items()} if isinstance(d, dict) else d


def proof(p):
    return renamed(p, {"mesure": "measured", "sortie": "output"})


def record(r):
    out = renamed(r, RECORD)
    old = str(out.pop("statut", None))
    out["status"] = STATUS.get(old, old.replace("traite", "handled", 1) if old.startswith("traite") else old)
    if "proof" in out:
        out["proof"] = proof(out["proof"])
    if isinstance(out.get("review"), dict):
        out["review"] = renamed(out["review"], {"bloquants": "blocking", "remarques": "remarks", "resume": "summary"})
    out["version"] = 1
    return out


def verdict_word(v):
    return VERDICT.get(v, v)


def effort(e):
    out = renamed(e, EFFORT)
    out["verdict"] = verdict_word(out.get("verdict"))
    return out


def triage(r):
    out = renamed(r, TRIAGE)
    if isinstance(out.get("verdict"), dict):
        v = renamed(out["verdict"], VERDICT_KEYS)
        v["verdict"] = verdict_word(v.get("verdict"))
        out["verdict"] = v
    if isinstance(out.get("counter"), dict):
        out["counter"] = renamed(out["counter"], {"garder": "keep", "raison": "reason"})
    return out


def answer(a):
    if not isinstance(a, dict):
        return a
    out = renamed(a, ANSWER)
    out["verdict"] = REVIEW.get(out.get("verdict"), out.get("verdict"))
    out["checks"] = [renamed(v, {"element": "item", "trouve": "found", "ou": "where"})
                     for v in out.pop("verifications", []) or []]
    return out


def review(r):
    out = renamed(r, {"mesure": "measured", "avis": "answer", "opus_requis": "second_required",
                      "opus_echecs": "second_failures", "echecs": "first_failures", "apres": "after",
                      "erreur": "error", "verdict_final": "final", "raisons_finales": "final_reasons",
                      "relu_par": "reviewed_by", "quand": "at"})
    if isinstance(out.get("measured"), dict):
        m = renamed(out["measured"], {"vert": "green", "sortie": "output", "preuve": "proof"})
        m["proof"] = proof(m.get("proof"))
        out["measured"] = m
    if "answer" in out:
        out["answer"] = answer(out["answer"])
    if isinstance(second := out.pop("opus", None), dict):
        second = renamed(second, {"avis": "answer"})
        second["answer"] = answer(second.get("answer"))
        out["second"] = second
    if "final" in out:
        out["final"] = REVIEW.get(out["final"], out["final"])
    return out


def load(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def convert(old, repos=None, attempts=None):
    """{relative target: content (str)}, plus [(source folder, relative target folder)] to copy."""
    out, _copies = {}, []
    state = {k: record(v) for k, v in load(old / "boucle-etat.json", {}).items()}
    if state:
        out["loop-state.json"] = state
    closed = {k: v.get("closed_at") or "migrated" for k, v in state.items() if v["status"] == "closed_triage"}
    if closed:
        out["closed.json"] = closed
    reviews = {url: review(r) for url, r in load(old / "relectures-sonnet.json", {}).items()}
    if reviews:
        out["reviews.json"] = reviews
    for f in sorted(old.glob("difficulte-*.jsonl")):
        lines = []
        for line in f.read_text().splitlines():
            try:
                lines.append(json.dumps(effort(json.loads(line)), ensure_ascii=False))
            except ValueError:
                continue
        out[f.name.replace("difficulte-", "effort-", 1)] = "\n".join(lines) + "\n"
    for folder in sorted(p for p in old.glob("20??-??-??-*") if p.is_dir()):
        for f in sorted(folder.iterdir()):
            if f.name.endswith(".dossier.md"):
                out[f"{folder.name}/{f.name}"] = f
            elif f.suffix == ".json" and f.stem.isdigit():
                data = load(f, None)
                if data is not None:
                    out[f"{folder.name}/{f.name}"] = (triage(data), f.stat().st_mtime)
    if repos:
        out["repos.json"] = {k: renamed(v, REPO) for k, v in load(repos, {}).items()}
    auto = load(old / "depots-auto.json", {})
    if auto:
        out["repos-discovered.json"] = {k: renamed(v, REPO) for k, v in auto.items()}
    if attempts:
        for v in state.values():
            source = attempts / str(v.get("agent"))
            if v.get("agent") and (source / "rapport.json").exists():
                rep = load(source / "rapport.json", {})
                test = rep.get("test") or {}
                out[f"attempts/{v['agent']}/report.json"] = {
                    "base": rep.get("rev"), "began": rep.get("debut"), "test_ok": test.get("ok"),
                    "test_tail": test.get("fin"), "error": rep.get("erreur_pi"), "outside": rep.get("hors_copie") or [],
                    "status": "outside" if "sorti" in (rep.get("statut") or "") else "done", "model": v.get("model")}
                if (source / "diff.patch").exists():
                    out[f"attempts/{v['agent']}/diff.patch"] = source / "diff.patch"
    return out


def old_loop_busy(old):
    """The old runs hold these locks, but the continuous one works on a ticket without any: processes are read too."""
    for f in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = f.read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        if args and "python" in args[0] and any(Path(a).name in ("boucle.py", "relire.py") for a in args[1:]):
            return True
    for name in ("hebdo.lock", "relectures-sonnet.lock"):
        if (old / name).exists():
            with open(old / name, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
    return False


def write(target, content):
    target.parent.mkdir(parents=True, exist_ok=True)
    mtime = None
    if isinstance(content, tuple):
        content, mtime = content
    if isinstance(content, Path):
        shutil.copy2(content, target)
        return
    target.write_text(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=1))
    if mtime:        # the engine orders triages and lists by time
        os.utime(target, (mtime, mtime))


def main(argv=None):
    a = argparse.ArgumentParser(description="Convert the French fork's run folder to this engine's layout.")
    a.add_argument("old", type=Path)
    a.add_argument("--repos", type=Path, help="its depots.json")
    a.add_argument("--attempts", type=Path, help="folder of the agent results kept by id (rapport.json, diff.patch)")
    a.add_argument("--apply", action="store_true")
    o = a.parse_args(argv)
    if not o.old.is_dir():
        sys.exit(f"{o.old} is not a folder")
    if old_loop_busy(o.old):
        sys.exit("the old loop or review is running: stop it first")
    out = config.runs_dir()
    if (out / "loop-state.json").exists():
        sys.exit(f"{out}/loop-state.json exists: already migrated (move it away to do it again)")
    files = convert(o.old, o.repos, o.attempts)
    times = {p.name: p.stat().st_mtime for p in o.old.glob("difficulte-*.jsonl")}
    for name, content in files.items():
        target = config.base_dir() / name if name == "repos.json" else \
            config.state_dir() / name if name == "repos-discovered.json" else out / name
        if not o.apply:
            continue
        if name == "repos.json" and target.exists():
            print(f"{target} exists: kept")
            continue
        write(target, content)
        old_name = name.replace("effort-", "difficulte-", 1)
        if old_name in times:
            os.utime(target, (times[old_name],) * 2)
    state = files.get("loop-state.json", {})
    counts = {}
    for v in state.values():
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    print(f"{'wrote' if o.apply else 'would write'} {len(files)} file(s) to {out}: {len(state)} ticket(s) {counts}")


if __name__ == "__main__":
    main()
