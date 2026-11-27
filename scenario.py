#!/usr/bin/env python3
"""Generate and compare native C Angband scenario saves."""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCK = "/tmp/angband-validation.lock"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_manifest(scenario):
    manifest = json.loads((scenario / "scenario.json").read_text())
    builds = manifest["builds"]
    cases = manifest["cases"]
    if not builds or not cases or manifest["generator"] not in builds:
        raise ValueError("specify builds, cases and a generator build")
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) for name in (*builds, *cases)):
        raise ValueError("build and case names must use lowercase letters, digits and hyphens")
    if not all(re.fullmatch(r"[a-f0-9]{40}", commit) for commit in builds.values()):
        raise ValueError("each build must name a full Git commit SHA")
    if not re.fullmatch(r"[a-f0-9]{40}:.+", manifest["borg_config"]):
        raise ValueError("borg_config must be a full Git commit SHA followed by :path")
    saves = [case["save"] for case in cases.values()]
    if len(set(saves)) != len(saves) or not all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) for name in saves
    ):
        raise ValueError("save names must be unique, simple filenames")
    for case in cases.values():
        if case["expect"].keys() != builds.keys():
            raise ValueError("every case needs expectations for every build")
        for expect in case["expect"].values():
            if expect["passed"] not in (0, 1) or not expect["matches"]:
                raise ValueError("expectations need a 0/1 pass count and log patterns")
            for pattern in expect["matches"]:
                re.compile(pattern)
    for first, second, mode in manifest["identical_logs"]:
        if first not in builds or second not in builds or first == second or mode not in cases:
            raise ValueError(f"invalid log comparison {first}, {second}, {mode}")
    return manifest


def logged(command, log, *, cwd=None, env=None, lock=False):
    if lock:
        command = ["flock", LOCK, *command]
    with log.open("wb") as stream:
        result = subprocess.run(command, cwd=cwd, env=env, stdout=stream,
                                stderr=subprocess.STDOUT, check=False)
    if result.returncode:
        raise ValueError(f"exit {result.returncode} from {shlex.join(command)}. See {log}")
    return ANSI.sub("", log.read_text(errors="replace"))


def export_source(repo, commit, source):
    # Export a committed tree without registering worktrees in the tracker.
    source.mkdir()
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", str(repo), "archive", commit], stdout=archive, check=True)
        archive.seek(0)
        subprocess.run(["tar", "-xf", "-", "-C", str(source)], stdin=archive, check=True)


def build_game(repo, commit, label, out, scenario, frontend, jobs):
    source = out / "sources" / label
    build = out / "builds" / label
    export_source(repo, commit, source)
    # Give the exported build its own version even when out is inside a repo.
    (source / "version").write_text(f"-g{commit[:12]}")
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(source.parent))
    with (source / "CMakeLists.txt").open("a") as cmake:
        cmake.write('\ninclude("${SCENARIO_TARGETS}")\n')
    print(f"Building {label} at {commit}", flush=True)
    logged(
        ["cmake", "-S", str(source), "-B", str(build),
         f"-DSCENARIO_TARGETS={ROOT / 'scenario-targets.cmake'}", f"-DSCENARIO_DIR={scenario}",
         "-DSUPPORT_BORG=ON", "-DSUPPORT_TEST_FRONTEND=ON", "-DCMAKE_BUILD_TYPE=Debug",
         f"-DSUPPORT_{frontend.upper()}_FRONTEND=ON"],
        out / "logs" / f"configure-{label}.log", env=env, lock=True,
    )
    logged(
        ["cmake", "--build", str(build), "--parallel", str(jobs), "--target",
         "scenario-savegen", "scenario-saveplay", "OurExecutable", "TransferLib"],
        out / "logs" / f"build-{label}.log", env=env, lock=True,
    )
    return build / "game"


def new_profile(directory, config):
    (directory / "save").mkdir(parents=True)
    (directory / "borg.txt").write_bytes(config)
    return directory


def run_fixture(game, phase, profile, mode, save, log):
    env = dict(os.environ, SCENARIO_PROFILE=str(profile), SCENARIO_MODE=mode, SCENARIO_SAVE=save)
    return logged([str(game / f"scenario-{phase}"), "-v"], log, cwd=game, env=env, lock=True)


def test_summary(text, passed):
    # Angband's unit-test main may exit zero even after a failed assertion.
    return re.findall(r"^.* finished: (\d+)/1 passed$", text, re.MULTILINE) == [str(passed)]


def run(args):
    scenario = args.scenario.resolve()
    manifest = load_manifest(scenario)
    repo = args.repo.resolve()
    config = subprocess.check_output(["git", "-C", str(repo), "show", manifest["borg_config"]])
    for commit in set(manifest["builds"].values()):
        subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{commit}^{{commit}}"], check=True)
    if args.out:
        out = args.out.resolve()
        if "=" in str(out):
            raise ValueError("the Angband directory arguments require an output path without '='")
        out.mkdir(parents=True)
    else:
        out = Path(tempfile.mkdtemp(prefix="angband-scenario-")).resolve()
    print(f"Output directory {out}", flush=True)
    for name in ("sources", "builds", "logs", "play"):
        (out / name).mkdir()
    fixture = out / "fixture"
    fixture.mkdir()
    for name in ("savegen.c", "saveplay.c"):
        shutil.copyfile(scenario / name, fixture / name)
    (fixture / "scenario.json").write_text(json.dumps(manifest, indent=2) + "\n")
    games = {
        label: build_game(repo, commit, label, out, fixture, args.frontend, args.jobs)
        for label, commit in manifest["builds"].items()
    }
    generator = new_profile(out / "generated", config)
    saves = {}
    rows = {}
    good = True
    for mode, case in manifest["cases"].items():
        name = case["save"]
        log = out / "logs" / f"generate-{mode}.log"
        text = run_fixture(games[manifest["generator"]], "savegen", generator, mode, name, log)
        original = generator / "save" / name
        if not test_summary(text, 1) or not original.is_file() or not original.stat().st_size:
            raise ValueError(f"generator did not produce {name}. See {log}")
        digest = sha256(original)
        saves[mode] = {"filename": name, "sha256": digest}
        rows[mode] = {}
        for label, game in games.items():
            profile = new_profile(out / "observers" / label / mode, config)
            copy = profile / "save" / name
            shutil.copyfile(original, copy)
            log = out / "logs" / f"observe-{label}-{mode}.log"
            text = run_fixture(game, "saveplay", profile, mode, name, log)
            expect = case["expect"][label]
            missing = []
            matched = []
            for pattern in expect["matches"]:
                match = re.search(pattern, text, re.MULTILINE)
                if match:
                    matched.append(match.group())
                else:
                    missing.append(pattern)
            summary_ok = test_summary(text, expect["passed"])
            loaded = bool(re.search(r"^LOADED ", text, re.MULTILINE))
            save_unchanged = copy.is_file() and sha256(copy) == digest
            ok = summary_ok and loaded and save_unchanged and not missing
            rows[mode][label] = {
                "ok": ok, "expected_assertion_count": expect["passed"], "summary_ok": summary_ok,
                "loaded": loaded, "save_unchanged": save_unchanged,
                "matched": matched, "missing_patterns": missing,
                "log": str(log.relative_to(out)), "log_sha256": sha256(log),
            }
            good &= ok
            print(f"{label}/{mode} {'OK' if ok else f'FAIL (see {log})'}", flush=True)

    comparisons = []
    for first, second, mode in manifest["identical_logs"]:
        a = out / rows[mode][first]["log"]
        b = out / rows[mode][second]["log"]
        identical = a.read_bytes() == b.read_bytes()
        comparisons.append({"case": mode, "builds": [first, second], "identical": identical})
        good &= identical
        print(f"{first}/{second}/{mode} {'byte-identical' if identical else 'logs differ'}")

    result = {
        "scenario": scenario.name, "issue": manifest["issue"], "builds": manifest["builds"],
        "generator": manifest["generator"], "borg_config": manifest["borg_config"],
        "borg_config_sha256": sha256(generator / "borg.txt"), "frontend": args.frontend,
        "saves": saves, "observations": rows, "comparisons": comparisons, "ok": good,
    }
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"Result {out / 'result.json'}")
    return 0 if good else 1


def play(args):
    out = args.out.resolve()
    result = json.loads((out / "result.json").read_text())
    if args.build not in result["builds"] or args.case not in result["saves"]:
        raise ValueError(f"unknown build or case. See {out / 'result.json'}")
    frontend = args.frontend or result["frontend"]
    if frontend not in (result["frontend"], "test"):
        raise ValueError(f"run was built for {result['frontend']}; choose that frontend or test")
    save = result["saves"][args.case]
    name = save["filename"]
    original = out / "generated" / "save" / name
    config = out / "generated" / "borg.txt"
    if sha256(original) != save["sha256"] or sha256(config) != result["borg_config_sha256"]:
        raise ValueError("save or Borg config differs from the run receipt")
    session = Path(tempfile.mkdtemp(prefix=f"{args.build}-{args.case}-", dir=out / "play"))
    profile = new_profile(session / "profile", config.read_bytes())
    shutil.copyfile(original, profile / "save" / name)
    game = out / "builds" / args.build / "game"
    command = [
        "./angband", f"-m{frontend}", f"-duser={profile}", f"-dsave={profile / 'save'}",
        f"-dscores={session / 'scores'}", f"-darchive={session / 'archive'}",
        f"-dpanic={session / 'panic'}",
    ]
    if frontend == "test":
        # init_test() clears -u, so scripted keys must load via the menu.
        command.append("-c")
    else:
        command.append(f"-u{name}")
    command = ["flock", LOCK, *command]
    print(f"cd {shlex.quote(str(game))} && {shlex.join(command)}", flush=True)
    return subprocess.run(command, cwd=game, check=False).returncode


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    compare = sub.add_parser("run", help="build, generate saves, and compare all cases")
    compare.add_argument("scenario", type=Path, help="directory containing scenario.json and fixture sources")
    compare.add_argument("--repo", type=Path, required=True, help="Angband Git clone with the pinned objects")
    compare.add_argument("--out", type=Path, help="new output directory (default: temporary directory)")
    compare.add_argument("--jobs", type=positive_int, default=2)
    compare.add_argument("--frontend", choices=("x11", "gcu"), default="x11")
    compare.set_defaults(action=run)

    launch = sub.add_parser("play", help="open a fresh copy of a generated save in a selected build")
    launch.add_argument("out", type=Path, help="output directory from run")
    launch.add_argument("build")
    launch.add_argument("case")
    launch.add_argument("--frontend", choices=("x11", "gcu", "test"))
    launch.set_defaults(action=play)
    args = parser.parse_args()
    try:
        return args.action(args)
    except (OSError, ValueError, KeyError, TypeError, re.error, subprocess.CalledProcessError) as error:
        print(f"scenario: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
