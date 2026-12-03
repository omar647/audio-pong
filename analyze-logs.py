import argparse
import csv
import glob
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
LEVELS = {1: "easy", 2: "hard", 3: "insane"}

parser = argparse.ArgumentParser(description="Summarize audio pong logs")
parser.add_argument("files", nargs="*")
parser.add_argument("--block", type=int, default=10, help="attempts per block for return-rate mean and SD")
parser.add_argument("--out", default=os.path.join(HERE, "logs", "summary"))
args = parser.parse_args()

files = args.files or sorted(glob.glob(os.path.join(HERE, "logs", "p*.csv")))
if not files:
    raise SystemExit("no logs found; play a game first (logs are written to logs/)")

rows = []
for path in files:
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            r["session"] = os.path.basename(path)
            rows.append(r)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return np.nan


def mean_sd(values):
    v = np.array([x for x in values if not np.isnan(x)], dtype=float)
    if len(v) == 0:
        return np.nan, np.nan, 0
    return float(v.mean()), float(v.std(ddof=1)) if len(v) > 1 else np.nan, len(v)


def fmt(m, sd, n, unit=""):
    if n == 0:
        return "-"
    if np.isnan(sd):
        return f"{m:.1f}{unit} (n={n}, SD needs 2+ values)"
    return f"{m:.1f} ± {sd:.1f}{unit} (n={n})"


summary = []
print(f"{len(files)} log file(s), {len(rows)} events\n")
print("GAME")
for level, name in LEVELS.items():
    game = [r for r in rows if r["mode"] == "game" and r["level"] == str(level)]
    attempts = [1 if r["event"] == "return" else 0 for r in game if r["event"] in ("return", "miss")]
    if not attempts:
        continue
    blocks = [np.mean(attempts[i:i + args.block]) * 100 for i in range(0, len(attempts), args.block)
              if len(attempts[i:i + args.block]) == args.block] or [np.mean(attempts) * 100]
    rate = mean_sd(blocks)
    ret_err = mean_sd([abs(num(r["error_px"])) for r in game if r["event"] == "return"])
    miss_err = mean_sd([abs(num(r["error_px"])) for r in game if r["event"] == "miss"])
    rally = mean_sd([num(r["rally"]) for r in game if r["event"] in ("miss", "opp_miss")])
    print(f"  {name}: {sum(attempts)}/{len(attempts)} returned")
    print(f"    return rate per {args.block}-attempt block: {fmt(*rate, '%')}")
    print(f"    distance ball-to-paddle center on returns: {fmt(*ret_err, ' px')}")
    print(f"    distance ball-to-paddle center on misses:  {fmt(*miss_err, ' px')}")
    print(f"    rally length (paddle hits per point):      {fmt(*rally)}")
    summary.append(dict(level=name, attempts=len(attempts), returns=sum(attempts),
                        rate_mean=rate[0], rate_sd=rate[1], rate_blocks=rate[2],
                        ret_err_mean=ret_err[0], ret_err_sd=ret_err[1],
                        miss_err_mean=miss_err[0], miss_err_sd=miss_err[1],
                        rally_mean=rally[0], rally_sd=rally[1]))

practice = [r for r in rows if r["event"] == "practice_target"]
sessions = sorted({r["session"] for r in practice})
if practice:
    print("\nPRACTICE")
    matched = [r for r in practice if r["detail"] == "matched"]
    t = mean_sd([num(r["seconds"]) for r in matched])
    err = mean_sd([abs(num(r["error_px"])) for r in practice if r["detail"] == "timeout"])
    print(f"  matched {len(matched)}/{len(practice)} targets")
    print(f"  time to match: {fmt(*t, ' s')}")
    print(f"  distance from target on timeouts: {fmt(*err, ' px')}")

if summary:
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out + ".csv", "w", newline="") as f:
        w = csv.DictWriter(f, list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    print(f"\nsummary table: {args.out}.csv")

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    raise SystemExit("install matplotlib for plots")

panels = (1 if summary else 0) * 2 + (1 if practice else 0)
if panels == 0:
    raise SystemExit
fig, axes = plt.subplots(1, panels, figsize=(5 * panels, 4))
axes = np.atleast_1d(axes)
i = 0
if summary:
    names = [s["level"] for s in summary]
    ax = axes[i]
    i += 1
    ax.bar(names, [s["rate_mean"] for s in summary], yerr=[np.nan_to_num(s["rate_sd"]) for s in summary],
           capsize=6, color="#4C78A8")
    ax.set_ylabel(f"return rate % (mean ± SD over {args.block}-attempt blocks)")
    ax.set_ylim(0, 105)
    ax.set_title("Returns by level")
    ax = axes[i]
    i += 1
    x = np.arange(len(names))
    ax.bar(x - 0.2, [s["ret_err_mean"] for s in summary], 0.4, yerr=[np.nan_to_num(s["ret_err_sd"]) for s in summary],
           capsize=5, label="returns", color="#54A24B")
    ax.bar(x + 0.2, [s["miss_err_mean"] for s in summary], 0.4, yerr=[np.nan_to_num(s["miss_err_sd"]) for s in summary],
           capsize=5, label="misses", color="#E45756")
    ax.axhline(25, color="gray", linestyle="--", linewidth=1, label="paddle half-height")
    ax.set_xticks(x, names)
    ax.set_ylabel("|ball - paddle center| px (mean ± SD)")
    ax.set_title("Aim error at the paddle")
    ax.legend()
if practice:
    ax = axes[i]
    stats = [mean_sd([num(r["seconds"]) for r in practice if r["session"] == s and r["detail"] == "matched"]) for s in sessions]
    ax.bar(range(1, len(sessions) + 1), [m for m, _, _ in stats], yerr=[np.nan_to_num(sd) for _, sd, _ in stats],
           capsize=5, color="#F58518")
    ax.set_xticks(range(1, len(sessions) + 1))
    ax.set_xlabel("practice session")
    ax.set_ylabel("seconds to match a note (mean ± SD)")
    ax.set_title("Practice: time to match")
fig.tight_layout()
fig.savefig(args.out + ".png", dpi=150)
print(f"plot: {args.out}.png")
