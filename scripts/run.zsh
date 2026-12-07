#!/bin/zsh
# Verifies every program's output, then times every program with hyperfine.
#
#   scripts/run.zsh             verify, then time, then write results/<date>.{json,md}
#   scripts/run.zsh --verify    verify only
#
# Verification runs first and any wrong answer stops the run before a single
# timing is taken. Each program is checked twice: at its small size against the
# Benchmarks Game's published output (expected/ref/), and at the size that is
# timed against the sha256 in expected/<program>.sha256.

source ${0:A:h}/lib.zsh
cd $ROOT

verify_only=0
[[ $1 == --verify ]] && verify_only=1

# With --verify, further arguments name the languages to check (default: all).
if (( verify_only && $# > 1 )); then LANGS=(${@:2}); fi

# Runs the program for a size and writes its output to stdout.
run_program() {  # <program> <language> <small|big>
  local prog=$1 lang=$2 size=$3 exe=$(exe $1 $2)

  if [[ $BIG[$prog] == - ]]; then
    if [[ $size == small ]]; then $exe < expected/ref/$prog.in; else $exe < $(input_for $prog); fi
  elif [[ $size == small ]]; then
    $exe $SMALL[$prog]
  else
    $exe $BIG[$prog]
  fi
}

failures=0
print "== verifying output"
for prog in $PROGRAMS; do
  for lang in $LANGS; do
    if [[ ! -x $(exe $prog $lang) ]]; then
      print "MISSING  $prog/$lang (run scripts/build.zsh)"
      failures=$((failures + 1))
      continue
    fi

    if ! run_program $prog $lang small | cmp -s - expected/ref/$prog.out; then
      print "WRONG    $prog/$lang at the small size"
      failures=$((failures + 1))
      continue
    fi

    if [[ -n ${DNF[$prog:$lang]} ]]; then
      print "ok       $prog/$lang at the small size only (DNF: ${DNF[$prog:$lang]})"
      continue
    fi

    got=$(run_program $prog $lang big | shasum -a 256 | cut -d' ' -f1)
    want=$(cut -d' ' -f1 expected/$prog.sha256)

    if [[ $got != $want ]]; then
      print "WRONG    $prog/$lang at the timed size"
      failures=$((failures + 1))
    else
      print "ok       $prog/$lang"
    fi
  done
done

if (( failures > 0 )); then
  print "== $failures program(s) failed verification; no timings taken"
  exit 1
fi
(( verify_only )) && exit 0

# BENCH_RAW: keep hyperfine's JSON in that directory and write no report (scripts/saved.py).
stamp=$(date +%Y-%m-%d)
raw=${BENCH_RAW:-$ROOT/results/.raw-$stamp}
[[ -z $BENCH_RAW ]] && rm -rf $raw
mkdir -p $raw results

print "== timing"
uptime > $raw/load-start.txt
for prog in $PROGRAMS; do
  args=(-N --warmup 3 --runs 10 --output null --export-json $raw/$prog.json)
  cmds=()

  timed=()
  for lang in $LANGS; do [[ -z ${DNF[$prog:$lang]} ]] && timed+=($lang); done
  if [[ $BIG[$prog] == - ]]; then
    args+=(--input $(input_for $prog))
    for lang in $timed; do cmds+=(-n $lang $(exe $prog $lang)); done
  else
    for lang in $timed; do cmds+=(-n $lang "$(exe $prog $lang) $BIG[$prog]"); done
  fi

  print -- "-- $prog"
  hyperfine $args $cmds || exit 1
done

uptime > $raw/load-end.txt
[[ -n $BENCH_RAW ]] && exit 0
python3 -I scripts/report.py $raw $stamp && rm -rf $raw
