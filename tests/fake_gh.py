#!/usr/bin/env python3
"""A gh that only knows one private or public repository, served from a local bare repository. Every call is logged; an
unknown command fails."""
import json
import os
import subprocess
import sys

folder = os.environ["FAKE_GH"]
with open(f"{folder}/world.json") as f:
    world = json.load(f)
args = sys.argv[1:]
with open(f"{folder}/calls.jsonl", "a") as f:
    f.write(json.dumps(args) + "\n")


def option(name, default=None):
    return args[args.index(name) + 1] if name in args else default


def head(branch):
    return subprocess.run(["git", "-C", world["bare"], "rev-parse", f"refs/heads/{branch}"], capture_output=True,
                          text=True, check=True).stdout.strip()


def save():
    with open(f"{folder}/world.json", "w") as f:
        json.dump(world, f)


def view(pr):
    message = subprocess.run(["git", "-C", world["bare"], "log", "-1", "--format=%s%n%n%b", head(pr["headRefName"])],
                             capture_output=True, text=True, check=True).stdout.split("\n", 2)
    return {"number": 7, "title": "t", "baseRefName": "main", "comments": [], "reviews": [], "files": [],
            "commits": [{"messageHeadline": message[0], "messageBody": message[2]}], "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN", "statusCheckRollup": [], "headRefOid": head(pr["headRefName"]), **pr,
            **world.get("view", {})}


verb = args[:2]
if " ".join(verb) in world.get("fail", []):
    sys.exit("HTTP 405: refused by the test")
if verb == ["repo", "view"]:
    if world["visibility"] is None:
        sys.exit("HTTP 404: Not Found")
    print(world["visibility"])
elif verb == ["issue", "view"]:
    print(json.dumps({"title": "add returns the wrong sum", "body": "add(2, 2) gives 5", "state": world["issue"],
                      "updatedAt": world.get("updated", "2000-01-01T00:00:00Z")}))
elif verb == ["issue", "list"]:
    print(json.dumps(world.get("issues", [])))
elif args[:1] == ["api"] and len(args) > 1 and args[1].startswith("repos/") and "/check-runs" in args[1]:
    print(json.dumps({"check_runs": world.get("base_checks", [])}))
elif args[:2] == ["api", "user"]:
    print("acme")
elif args[:2] == ["api", "user/orgs"]:
    print("")
elif verb == ["repo", "list"]:
    print(json.dumps(world.get("repos", [])))
elif verb == ["pr", "list"]:
    print(json.dumps([view(p) for p in world["prs"] if p["state"] == "OPEN"]))
elif verb == ["pr", "view"]:
    print(json.dumps(view(next(p for p in world["prs"] if p["url"] == args[2]))))
elif verb == ["pr", "create"]:
    if option("--label") not in world.get("labels", []):
        sys.exit("could not add label: not found")
    url = f"https://github.com/acme/shop/pull/{len(world['prs']) + 1}"
    world["prs"].append({"url": url, "state": "OPEN", "headRefName": option("--head"), "body": option("--body"),
                         "labels": [{"name": option("--label")}]})
    save()
    print(url)
elif verb in (["pr", "merge"], ["pr", "close"]):
    for p in world["prs"]:
        if p["url"] == args[2]:
            p["state"] = "MERGED" if verb[1] == "merge" else "CLOSED"
    save()
elif verb == ["label", "create"]:
    world.setdefault("labels", []).append(args[2])
    save()
elif verb in (["pr", "comment"], ["pr", "edit"], ["issue", "comment"], ["issue", "close"]):
    pass
else:
    sys.exit(f"fake gh: unknown command {args[:3]}")
