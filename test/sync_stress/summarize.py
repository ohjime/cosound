"""Convert one benchmark JSONL file to a compact CSV or Markdown table."""
import argparse
import csv
import json
import sys

FIELDS = ["receivers", "tracks", "rooms", "mode", "seconds", "sockets", "web_cpu_pct",
          "db_cpu_pct", "redis_cpu_pct", "web_mib", "db_mib", "redis_mib", "clock_p95_ms",
          "server_clock_work_p95_ms", "state_p95_ms", "state_bytes", "state_ok", "state_429",
          "state_other", "presence_ok", "presence_429", "presence_other", "startup_429",
          "update_seen", "update_under_2s", "update_expected", "update_p95_ms"]


def summarize(r):
    counts, lat, resources = r["counts"], r["p95_ms"], r["resources"]
    state, presence = counts.get("state", {}), counts.get("presence", {})
    p = r["updates"][0]
    result = [r[k] for k in ("receivers", "tracks", "rooms", "mode")]
    result.extend([r["duration_s"], r["connected_at_end"]])
    result.extend(resources[k]["avg_cpu_pct_one_core"] for k in ("web","db","redis"))
    result.extend(resources[k]["peak_sampled_mib"] for k in ("web","db","redis"))
    result.extend([lat.get("clock_rtt"), lat.get("clock_server_processing"), lat.get("state"),
                   r["mean_response_bytes"].get("state")])
    for kinds in (state,presence):
        result.extend([kinds.get("200",0), kinds.get("429",0),
                       sum(v for k,v in kinds.items() if k not in ("200","429"))])
    result.extend([sum(x.get("429",0) for x in r["startup_counts"].values()), p["received"],
                   p["before_2s_lead"], p["expected"], p["p95_refresh_ms"]])
    return dict(zip(FIELDS,result))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input")
    p.add_argument("--markdown", action="store_true")
    args = p.parse_args()
    with open(args.input) as f:
        rows = [summarize(json.loads(line)) for line in f if line.strip()]
    if args.markdown:
        cols = ["receivers","tracks","rooms","mode","web_cpu_pct","db_cpu_pct","clock_p95_ms",
                "state_p95_ms","state_ok","state_429","update_seen","update_under_2s","update_expected"]
        print("| " + " | ".join(cols) + " |")
        print("|" + "|".join(["---"]*len(cols)) + "|")
        for row in rows:
            print("| " + " | ".join("—" if row[c] is None else str(row[c]) for c in cols) + " |")
    else:
        w = csv.DictWriter(sys.stdout,fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
