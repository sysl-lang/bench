#!/usr/bin/env python3
"""The saved-results store: one timed result per (suite, task, language), re-timed only when it is stale.

    saved.py time <suite> <task> <lang> [--name N] [--invocations K] [--relinks N --rounds R]
        Builds and times ONE task in ONE language through the suite's own scripts and writes
        saved/<suite>/<task>/<name>.json (name defaults to lang). An awfy sysl timing is of N relinks
        (default 16, `ld -random_uuid`) each timed R times (default 3), interleaved; the entry's result
        has a "relinks" block (the per-build medians and their spread) and "link": "relinked". An entry
        without one is "single-link": one build, so its figure carries the layout noise of that link.
        `--relinks 0` times one build.
    saved.py selftest
        Checks the relink arithmetic and that every stored entry still reads.
    saved.py stale [<suite>]
        Lists every entry whose toolchain, benchmark source, machine or OS differs from now.
    saved.py show [<suite>]
        One line per entry: median, 95% interval, toolchain, date.
    saved.py seed-awfy <results .json> <lang>   /   saved.py seed-plb2 <results dir> <lang>
        Writes entries from a published run, refusing any whose sources changed since its commit.

Suites: bg (programs/, the Benchmarks Game), awfy (awfy/), plb2 (plb2/).
Languages are each suite's own names: bg sysl-idiomatic, cpp, c, ...; awfy sysl, cpp, c, rust, zig;
plb2 sysl, c, rust, ...

A sysl compiler other than the one on PATH: SYSL_DEV=<binary> SYSL_DEV_LIB=<library dir>. Its entry
records the binary's SHA-256 beside its --version, so a rebuilt compiler makes the entry stale.

Every timing is a heavy run: start this script under marshal (README.md, "Saved results").
"""

import datetime
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE = os.path.join(ROOT, "saved")

# The toolchain directories scripts/lib.zsh puts first on PATH, so a version is read from the compiler
# the suites build with.
os.environ["PATH"] = ":".join([os.path.expanduser("~/.local/gnat-16.1.0/bin"), "/Users/work/.cargo/bin",
                               "/opt/homebrew/bin", os.environ.get("PATH", "")])

AWFY_DIRS ={"sysl": "sysl", "cpp": "C++", "c": "C", "rust": "Rust", "zig": "Zig"}
PLB2_EXT = {"c": "c", "rust": "rs", "swift": "swift", "nim": "nim", "d": "d", "zig": "zig"}


def sh(argv, **kw):
    return subprocess.run(argv, capture_output=True, text=True, **kw).stdout


def first_line(argv):
    try:
        out = subprocess.run(argv, capture_output=True, text=True)
    except FileNotFoundError:
        return "missing: " + argv[0]
    return ((out.stdout or out.stderr).splitlines() or [""])[0].strip()


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def machine():
    return {"model": sh(["sysctl", "-n", "hw.model"]).strip(),
            "os": sh(["sw_vers", "-productVersion"]).strip() + " (" + sh(["sw_vers", "-buildVersion"]).strip() + ")"}


def sysl_binary():
    dev = os.environ.get("SYSL_DEV")
    if dev:
        return os.path.abspath(dev)
    return subprocess.run(["zsh", "-c", "whence -p sysl"], capture_output=True, text=True).stdout.strip()


def toolchain(suite, lang):
    """The version string of the compiler that builds (suite, lang), and the argv that printed it."""
    if lang.startswith("sysl"):
        binary = sysl_binary()
        return {"version": first_line([binary, "--version"]), "binary": binary,
                "binary_sha256": sha256_file(binary) if os.path.exists(binary) else None}
    clang = {"bg": {"c": "clang", "c-tuned": "clang", "cpp": "clang++"},
             "awfy": {"c": "clang", "cpp": "clang++"},
             "plb2": {"c": "cc"}}[suite].get(lang)
    if clang:
        return {"version": first_line([clang, "--version"]), "binary": clang}
    argv = {"rust": ["rustc", "--version"], "rust-tuned": ["rustc", "--version"], "zig": ["zig", "version"],
            "swift": ["swiftc", "--version"], "nim": ["nim", "--version"], "d": ["ldc2", "--version"],
            "go": ["go", "version"], "odin": ["odin", "version"], "c3": ["c3c", "--version"],
            "ada": ["gnatmake", "--version"], "fortran": ["gfortran", "--version"]}[lang]
    return {"version": first_line(argv), "binary": argv[0]}


def source_files(suite, task, lang):
    """Every file the benchmark's program for (suite, task, lang) is built from, relative to ROOT."""
    if suite == "bg":
        d = os.path.join("programs", task, lang)
    elif suite == "awfy":
        d = os.path.join("awfy", "benchmarks", AWFY_DIRS[lang])
    else:
        if lang == "sysl":
            return [os.path.join("plb2", "written", "sysl", task + ".sysl")]
        return [os.path.join("plb2", "upstream", "src", lang, task + "." + PLB2_EXT[lang])]
    out = []
    for base, dirs, files in os.walk(os.path.join(ROOT, d)):
        dirs[:] = [x for x in dirs if x not in ("target", ".zig-cache", "zig-cache")]
        out += [os.path.relpath(os.path.join(base, f), ROOT) for f in files if not f.startswith(".")]
    return sorted(out)


def sources(suite, task, lang):
    return {p: sha256_file(os.path.join(ROOT, p)) for p in source_files(suite, task, lang)}


def bootstrap_median(samples, seed=1, n=2000):
    rng = random.Random(seed)
    meds = sorted(statistics.median(rng.choices(samples, k=len(samples))) for _ in range(n))
    return [meds[int(0.025 * n)], meds[int(0.975 * n) - 1]]


def summarise(samples, unit):
    return {"unit": unit, "n": len(samples), "median": statistics.median(samples),
            "ci95_median": bootstrap_median(samples), "mean": statistics.mean(samples),
            "sd": statistics.stdev(samples) if len(samples) > 1 else 0.0, "samples": samples}


def hyperfine_samples(path):
    r = json.load(open(path))["results"][0]
    if "measurements" in r:
        return [m["time_wall_clock"]["value"] for m in r["measurements"]]
    return r["times"]


def awfy_samples(raw, lang, task):
    out = []
    for f in sorted(os.listdir(raw)):
        if f.endswith("-%s-%s.out" % (lang, task)):
            out += [int(m) / 1000.0 for m in re.findall(r"runtime: (\d+)us", open(os.path.join(raw, f)).read())]
    return out


# A sysl binary's speed depends on where the linker put its code, which a relink with nothing else changed
# (a new LC_UUID) can move by about 9% (Richards). So a sysl timing is taken over RELINKS builds of the
# same program, each linked with `-Wl,-random_uuid` (ld's own option: a random LC_UUID instead of a hash of
# the contents), the builds timed round-robin so drift falls on all of them alike.
# Richards, 16 relinks: the relink medians span 65.2 to 89.4 ms (sd 6.6 ms, 9%), so the mean of N medians has
# a standard error of 6.6/sqrt(N): 2.0% at 12, 1.65% at 16.
# Rounds only fix each median's own noise (about 0.5%), so three suffice.
DEFAULT_RELINKS = 16
DEFAULT_ROUNDS = 3


def relink_summary(per_relink, unit):
    """The result of a relinked timing: per_relink is one list of samples per build.

    The headline is the mean of the per-build medians; "relinks" holds the medians and their spread, which is
    the noise floor: a difference between two timings smaller than it is not a difference."""
    medians = [statistics.median(s) for s in per_relink]
    mean = statistics.mean(medians)
    pooled = summarise([x for s in per_relink for x in s], unit)
    pooled["relinks"] = {"method": "ld -random_uuid", "n": len(medians), "medians": medians,
                         "mean_of_medians": mean,
                         "sd_of_medians": statistics.stdev(medians) if len(medians) > 1 else 0.0,
                         "min": min(medians), "max": max(medians),
                         "spread_pct": 100.0 * (max(medians) - min(medians)) / mean}
    return pooled


def headline(result):
    """The figure to quote: the mean of the relink medians, or the plain median of a single-link entry."""
    r = result.get("relinks")
    return r["mean_of_medians"] if r else result["median"]


def uuid_of(binary):
    out = sh(["otool", "-l", binary])
    m = re.search(r"uuid ([0-9A-F-]+)", out)
    return m.group(1) if m else None


def time_awfy_relinked(env, awfy, task, lang, relinks, rounds):
    """Builds the sysl harness `relinks` times, then times each build `rounds` times, interleaved."""
    raw = tempfile.mkdtemp(prefix="saved-")
    build_dir = env.get("BUILD", os.path.join(awfy, "build"))
    bins = []
    for k in range(relinks):
        e = dict(env)
        e["SYSL_EXTRA_CFLAGS"] = (env.get("SYSL_EXTRA_CFLAGS", "") + " -Wl,-random_uuid").strip()
        run([os.path.join(awfy, "scripts", "build.zsh")], e)
        b = os.path.join(raw, "bin-%d" % k)
        shutil.copy2(os.path.join(build_dir, "harness-sysl"), b)
        bins.append(b)
    uuids = [uuid_of(b) for b in bins]
    if len(set(uuids)) != len(uuids):
        sys.exit("relinks did not get distinct UUIDs: %s" % uuids)
    for rnd in range(rounds):
        for j in range(relinks):
            k = (j + rnd) % relinks
            e = dict(env, HARNESS_SYSL=bins[k], INVOCATIONS="1")
            run([os.path.join(awfy, "scripts", "run.zsh"), os.path.join(raw, "k%d-r%d" % (k, rnd))], e)
    per = [[x for rnd in range(rounds)
            for x in awfy_samples(os.path.join(raw, "k%d-r%d" % (k, rnd)), lang, task)] for k in range(relinks)]
    result = relink_summary(per, "ms")
    result["relinks"]["uuids"] = uuids
    shape = {"invocations": relinks * rounds, "relinks": relinks, "invocations_per_relink": rounds,
             "iterations": int(env.get("ITERATIONS", "10"))}
    return result, shape, [os.path.join(awfy, "scripts", "run.zsh"), "<raw>"]


def path_for(suite, task, name):
    return os.path.join(STORE, suite, task, name + ".json")


def write(entry):
    p = path_for(entry["suite"], entry["task"], entry["name"])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        json.dump(entry, f, indent=1)
        f.write("\n")
    s = entry["result"]
    print("saved %s: median %.4g %s [%.4g, %.4g]%s" % (os.path.relpath(p, ROOT), headline(s), s["unit"],
                                                       *s["ci95_median"], relink_note(s)))


def relink_note(s):
    r = s.get("relinks")
    return "  (mean of %d relink medians, spread %.1f%%, sd %.3g)" % (
        r["n"], r["spread_pct"], r["sd_of_medians"]) if r else ""


def run(argv, env):
    if argv[0].endswith(".zsh") and not os.access(argv[0], os.X_OK):
        argv = ["zsh"] + argv
    print("+ " + " ".join(shlex.quote(a) for a in argv), flush=True)
    r = subprocess.run(argv, env=env)
    if r.returncode:
        sys.exit("failed (%d): %s" % (r.returncode, " ".join(argv)))


def time_one(suite, task, lang, name, invocations, relinks=0, rounds=0):
    env = dict(os.environ)
    dev = os.environ.get("SYSL_DEV")
    raw = tempfile.mkdtemp(prefix="saved-")
    tc = toolchain(suite, lang)
    if suite == "bg":
        # sysl-*-dev is the suite's own column for a SYSL_DEV compiler (scripts/lib.zsh).
        col = lang + "-dev" if dev and lang.startswith("sysl") else lang
        env["BENCH_PROGRAMS"] = task
        build = [os.path.join(ROOT, "scripts", "build.zsh"), col]
        if task in ("knucleotide", "revcomp", "regexredux") and col != "c":
            build.append("c")
        run(build, env)
        env.update(BENCH_LANGS=col, BENCH_RAW=raw)
        timing = [os.path.join(ROOT, "scripts", "run.zsh")]
        run(timing, env)
        result = summarise(hyperfine_samples(os.path.join(raw, task + ".json")), "s")
        shape = {"runs": result["n"], "warmup": 3}
    elif suite == "awfy":
        awfy = os.path.join(ROOT, "awfy")
        if dev and lang == "sysl":
            env["SYSL"] = dev
        env.update(LANGS=lang, BENCHMARKS=task)
        if invocations:
            env["INVOCATIONS"] = str(invocations)
        run([os.path.join(awfy, "scripts", "setup.zsh")], env)
        if lang == "sysl" and relinks:
            result, shape, timing = time_awfy_relinked(env, awfy, task, lang, relinks, rounds or DEFAULT_ROUNDS)
        else:
            run([os.path.join(awfy, "scripts", "build.zsh")], env)
            timing = [os.path.join(awfy, "scripts", "run.zsh"), raw]
            run(timing, env)
            result = summarise(awfy_samples(raw, lang, task), "ms")
            order = open(os.path.join(raw, "order.txt")).read().split("\n")
            shape = {"invocations": len([o for o in order if o.strip()]),
                     "iterations": int(env.get("ITERATIONS", "10"))}
        shape["inner"] = int(re.search(r"\b%s (\d+)" % task,
                                       open(os.path.join(awfy, "scripts", "config.zsh")).read()).group(1))
    else:
        plb2 = os.path.join(ROOT, "plb2")
        if dev and lang == "sysl":
            env.update(SYSL=dev, SYSL_LIB=os.environ.get("SYSL_DEV_LIB", ""))
        env.update(BENCH_LANGS=lang, BENCH_PROGRAMS=task, PLB2_RESULTS=raw)
        run([os.path.join(plb2, "scripts", "build.zsh")], env)
        run(["python3", "-I", os.path.join(plb2, "scripts", "verify.py")], env)
        timing = [os.path.join(plb2, "scripts", "time.zsh")]
        run(timing, env)
        result = summarise(hyperfine_samples(os.path.join(raw, "raw", "%s-%s.json" % (task, lang))), "s")
        shape = {"runs": result["n"], "warmup": 1}
    env_words = " ".join("%s=%s" % (k, env[k]) for k in
                         ("SYSL_DEV", "SYSL_DEV_LIB", "LANGS", "BENCHMARKS", "INVOCATIONS", "BENCH_PROGRAMS",
                          "BENCH_LANGS") if k in env)
    write({"suite": suite, "task": task, "lang": lang, "name": name,
           "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
           "machine": machine(), "toolchain": tc, "sources": sources(suite, task, lang),
           "command": "scripts/saved.py time %s %s %s --name %s%s" % (
               suite, task, lang, name, " --relinks %d --rounds %d" % (relinks, rounds or DEFAULT_ROUNDS)
               if "relinks" in result else ""),
           "suite_command": env_words + " " + " ".join(timing), "shape": shape, "result": result,
           "link": "relinked" if "relinks" in result else "single-link",
           "provenance": "timed"})


def entries(suite=None):
    for s in sorted(os.listdir(STORE)) if os.path.isdir(STORE) else []:
        if suite and s != suite:
            continue
        for task in sorted(os.listdir(os.path.join(STORE, s))):
            for f in sorted(os.listdir(os.path.join(STORE, s, task))):
                if f.endswith(".json"):
                    yield json.load(open(os.path.join(STORE, s, task, f)))


def staleness(e, now_machine):
    why = []
    tc = toolchain(e["suite"], e["lang"])
    if tc["version"] != e["toolchain"]["version"]:
        why.append("toolchain %r -> %r" % (e["toolchain"]["version"], tc["version"]))
    if e["toolchain"].get("binary_sha256") and tc.get("binary_sha256") != e["toolchain"]["binary_sha256"]:
        why.append("compiler binary changed (%s)" % tc["binary"])
    if sources(e["suite"], e["task"], e["lang"]) != e["sources"]:
        why.append("benchmark source changed")
    if now_machine != e["machine"]:
        why.append("machine/OS %s -> %s" % (e["machine"], now_machine))
    return why


def seed_awfy(path, lang):
    d = json.load(open(path))
    rel = os.path.relpath(os.path.abspath(path), ROOT)
    commit = sh(["git", "-C", ROOT, "log", "-1", "--format=%H", "--", rel]).strip()
    if not commit:
        sys.exit("%s is not committed: its sources cannot be proved" % rel)
    src = os.path.join("awfy", "benchmarks", AWFY_DIRS[lang])
    if sh(["git", "-C", ROOT, "diff", "--name-only", commit, "HEAD", "--", src]).strip() or \
            sh(["git", "-C", ROOT, "status", "--porcelain", "--", src]).strip():
        sys.exit("refused: %s changed since %s" % (src, commit[:9]))
    tc = toolchain("awfy", lang)
    recorded = d["toolchain"]["clang"][0] if lang in ("cpp", "c") else d["toolchain"][lang]
    # The run records rustc and zig as bare version numbers: the word must match whole.
    if not (tc["version"] == recorded or
            (lang in ("rust", "zig") and recorded in re.split(r"[\s()]+", tc["version"]))):
        sys.exit("refused: toolchain recorded %r, now %r" % (recorded, tc["version"]))
    m = machine()
    if d["machine"]["model"] != m["model"] or d["machine"]["macos"] != m["os"]:
        sys.exit("refused: machine %s %s, now %s" % (d["machine"]["model"], d["machine"]["macos"], m))
    for task, by_lang in d["runs"].items():
        samples = [us / 1000.0 for inv in by_lang[lang] for us in inv["iterations_us"]]
        write({"suite": "awfy", "task": task, "lang": lang, "name": lang, "date": d["started"],
               "machine": m, "toolchain": tc, "sources": sources("awfy", task, lang),
               "command": d["builds"][lang]["command"] + "; scripts/run.zsh (30 x 10, every benchmark)",
               "suite_command": "awfy/reproduce.zsh", "result": summarise(samples, "ms"),
               "shape": {"invocations": d["invocations"], "iterations": d["iterations"],
                         "inner": d["inner_iterations"][task]},
               "provenance": "seeded from %s at %s" % (rel, commit[:9])})


def seed_plb2(results, lang):
    meta = json.load(open(os.path.join(results, "meta.json")))
    rel = os.path.relpath(os.path.abspath(os.path.join(results, "meta.json")), ROOT)
    commit = sh(["git", "-C", ROOT, "log", "-1", "--format=%H", "--", rel]).strip()
    tc = toolchain("plb2", lang)
    m = machine()
    if not commit or tc["version"] != meta["toolchains"][lang] or meta["model"] != m["model"] or \
            meta["os"] != m["os"].split(" ")[0]:
        sys.exit("refused: commit %r, toolchain %r vs %r, machine %s %s vs %s" % (
            commit, meta["toolchains"].get(lang), tc["version"], meta["model"], meta["os"], m))
    for task in ("nqueen", "matmul", "sudoku", "bedcov"):
        srcs = source_files("plb2", task, lang) + ["plb2/scripts/flags.zsh"]
        if sh(["git", "-C", ROOT, "diff", "--name-only", commit, "HEAD", "--"] + srcs).strip():
            print("refused %s: its source or flags changed since %s" % (task, commit[:9]))
            continue
        samples = hyperfine_samples(os.path.join(results, "raw", "%s-%s.json" % (task, lang)))
        write({"suite": "plb2", "task": task, "lang": lang, "name": lang, "date": meta["date"],
               "machine": m, "toolchain": tc, "sources": sources("plb2", task, lang),
               "command": "plb2/scripts/build.zsh; plb2/scripts/time.zsh (flags %s)" % meta["flags"][lang],
               "suite_command": "plb2/reproduce.zsh", "result": summarise(samples, "s"),
               "shape": {"runs": len(samples), "warmup": 1},
               "provenance": "seeded from %s at %s" % (os.path.dirname(rel), commit[:9])})


def selftest():
    """Checks the relink arithmetic and that single-link entries (no "relinks" key) still read."""
    r = relink_summary([[10.0, 12.0, 11.0], [20.0, 22.0, 21.0], [15.0, 15.0, 15.0]], "ms")
    rl = r["relinks"]
    assert rl["medians"] == [11.0, 21.0, 15.0], rl
    assert abs(rl["mean_of_medians"] - 47.0 / 3) < 1e-9
    assert rl["min"] == 11.0 and rl["max"] == 21.0
    assert abs(rl["spread_pct"] - 100 * 10 / (47.0 / 3)) < 1e-9
    assert abs(rl["sd_of_medians"] - statistics.stdev([11.0, 21.0, 15.0])) < 1e-9
    assert r["n"] == 9 and r["median"] == 15.0
    assert headline(r) == 47.0 / 3
    single = summarise([1.0, 2.0, 3.0], "ms")
    assert headline(single) == 2.0 and relink_note(single) == ""
    one = relink_summary([[5.0, 7.0]], "ms")
    assert one["relinks"]["sd_of_medians"] == 0.0 and one["relinks"]["spread_pct"] == 0.0
    for e in entries():
        headline(e["result"])
    print("selftest ok")


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == "time":
        name, inv, pos, relinks, rounds = None, None, [], None, None
        it = iter(rest)
        for a in it:
            if a == "--name":
                name = next(it)
            elif a == "--invocations":
                inv = int(next(it))
            elif a == "--relinks":
                relinks = int(next(it))
            elif a == "--rounds":
                rounds = int(next(it))
            else:
                pos.append(a)
        suite, task, lang = pos
        if relinks is None:
            relinks = DEFAULT_RELINKS if suite == "awfy" and lang == "sysl" else 0
        time_one(suite, task, lang, name or lang, inv, relinks, rounds)
    elif cmd == "selftest":
        selftest()
    elif cmd in ("stale", "show"):
        m = machine()
        n = 0
        for e in entries(rest[0] if rest else None):
            r = e["result"]
            tag = "%s/%s/%s" % (e["suite"], e["task"], e["name"])
            if cmd == "show":
                print("%-36s %10.4g %s [%.4g, %.4g]  %s  %s%s" % (
                    tag, headline(r), r["unit"], *r["ci95_median"], e["toolchain"]["version"], e["date"][:10],
                    relink_note(r) if "relinks" in r else "  single-link" if e["lang"].startswith("sysl") else ""))
            else:
                why = staleness(e, m)
                if why:
                    n += 1
                    print("STALE %s: %s" % (tag, "; ".join(why)))
        if cmd == "stale":
            print("%d stale" % n)
    elif cmd == "seed-awfy":
        seed_awfy(*rest)
    elif cmd == "seed-plb2":
        seed_plb2(*rest)
    else:
        sys.exit("unknown command %r (saved.py --help)" % cmd)


if __name__ == "__main__":
    main(sys.argv[1:])
