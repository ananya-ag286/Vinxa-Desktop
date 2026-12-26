"""Summarise the streaming benchmark runs (bench/results/asr/s*.json) as a markdown table."""
from __future__ import annotations
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import RESULTS  # noqa: E402


def f(v, d=2):
    return "-" if v is None else f"{v:.{d}f}"


def main() -> None:
    rows = []
    for p in sorted(RESULTS.glob("s[0-9]*.json"), key=lambda x: int(x.stem.split("_")[0][1:])):
        r = json.loads(p.read_text(encoding="utf-8"))
        a, res = r["args"], r["resources"]
        lat, q = r["final_latency_after_phrase_end_s"], r.get("queue", {})
        sp = r.get("speakers") or {}
        it = r.get("interim_latency_s")
        first = r.get("time_to_first_interim_from_speech_start_s")
        rows.append(f"| {p.stem} | {a['model']} t{a['threads']} w{a['workers']} i{a['instances']} | {a['minutes']:.0f} | {a['lang']} | {a['interim']} | {a['speakers']} | "
                    f"{f(lat['p50'])} / {f(lat['p90'])} / {f(lat['max'])} | {f(r['final_decode_s']['p50'])} | {f(r['final_queue_wait_s']['p90'])} | {f(r['decode_utilisation'])} | "
                    f"{f(q.get('max_backlog_audio_s'), 1)} / {f(q.get('backlog_audio_slope_s_per_s'), 3)} | {f(r.get('drain_after_end_s'), 1)} | "
                    f"{f(res['proc_cpu_pct_of_system_avg'], 0)} / {f(res['sys_cpu_pct_avg'], 0)} | {f(res['rss_added_peak_mb'], 0)} | {f(res['sys_avail_min_mb'], 0)} | "
                    f"{f(max(v['max'] for v in r['feeder_lateness_ms'].values()), 0)} | {sp.get('speakers_found', '-')} / {f(sp.get('label_wait_ms_p95'), 0)} | "
                    f"{f(r['mic_wer']['wer'] * 100 if r.get('mic_wer', {}).get('wer') is not None else None, 1)} | "
                    f"{(f(first['p50']) + ' / ' + f(it['p50'])) if it else '-'} |")
    print("| run | model/threads/workers/instances | min | lang | interim | CAM++ | final latency after phrase end p50/p90/max (s) | decode p50 (s) | queue wait p90 (s) | decode utilisation | backlog max (s)/slope | drain (s) | CPU proc/sys % | RSS added (MB) | min free RAM (MB) | feeder late max (ms) | speakers/label p95 (ms) | mic WER % | first interim p50 / interim latency p50 (s) |")
    print("|" + "---|" * 19)
    print("\n".join(rows))


if __name__ == "__main__":
    main()
