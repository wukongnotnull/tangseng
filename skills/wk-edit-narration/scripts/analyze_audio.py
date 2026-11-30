#!/usr/bin/env python3
"""Inspect speech bursts, validate cut boundaries, and build/verify uniform-silence cuts on 16-bit PCM WAV."""

import argparse
from array import array
import json
import math
from pathlib import Path
import sys
import wave

try:
    import numpy as np  # type: ignore
except ImportError:  # pragma: no cover - stdlib fallback
    np = None


def load_rms_10ms(wav_path: Path):
    """Return (db_list, rate, total_frames, total_dur_s) at 10 ms resolution."""
    with wave.open(str(wav_path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() not in (1, 2):
            raise ValueError("Input must be a mono or stereo 16-bit PCM WAV")
        rate = w.getframerate()
        channels = w.getnchannels()
        total_frames = w.getnframes()
        raw = w.readframes(total_frames)

    step = max(1, rate // 100)  # 10 ms per window
    total_dur = total_frames / rate

    if np is not None:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        n_win = len(samples) // step
        if n_win == 0:
            return [], rate, total_frames, total_dur
        wins = samples[: n_win * step].reshape(n_win, step)
        rms = np.sqrt(np.mean(wins ** 2, axis=1) + 1e-12) / 32768.0
        db = (20.0 * np.log10(np.maximum(rms, 1e-9))).tolist()
        return db, rate, total_frames, total_dur

    samples = array("h")
    samples.frombytes(raw)
    n_win = total_frames // step
    db = []
    scale = 1.0 / 32768.0
    for win_idx in range(n_win):
        base = win_idx * step * channels
        sq_sum = 0.0
        if channels == 1:
            for i in range(step):
                v = samples[base + i] * scale
                sq_sum += v * v
        else:
            for i in range(step):
                p = base + i * 2
                v = 0.5 * (samples[p] + samples[p + 1]) * scale
                sq_sum += v * v
        rms = math.sqrt(sq_sum / step + 1e-12)
        db.append(20.0 * math.log10(max(rms, 1e-9)))
    return db, rate, total_frames, total_dur


def percentile(sorted_vals, pct):
    if not sorted_vals:
        return -99.0
    pos = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def cmd_bursts(args):
    db, _, _, total_dur = load_rms_10ms(args.wav)
    if not db:
        raise ValueError("Audio is shorter than 10 ms")

    t0 = max(0.0, args.start)
    t1 = total_dur if args.end is None else min(total_dur, args.end)
    if t0 >= t1:
        raise ValueError(f"Invalid window [{t0:.3f}, {t1:.3f}]")

    sorted_db = sorted(db)
    pcts = [round(percentile(sorted_db, p), 1) for p in (5, 10, 25, 50, 75, 90, 95)]
    print(f"Duration: {total_dur:.3f} s | 10ms RMS percentiles (5,10,25,50,75,90,95): {pcts}")

    i0 = max(0, int(t0 * 100))
    i1 = min(len(db), int(math.ceil(t1 * 100)))
    active = [db[idx] > args.thresh for idx in range(i0, i1)]
    bridge_n = int(round(args.bridge * 100))

    idx = 0
    while idx < len(active):
        if active[idx]:
            idx += 1
            continue
        j = idx
        while j < len(active) and not active[j]:
            j += 1
        if idx > 0 and j < len(active) and (j - idx) <= bridge_n:
            for k in range(idx, j):
                active[k] = True
        idx = j

    bursts = []
    idx = 0
    while idx < len(active):
        if not active[idx]:
            idx += 1
            continue
        j = idx
        while j < len(active) and active[j]:
            j += 1
        if (j - idx) >= 4:  # >= 40 ms
            st = (i0 + idx) / 100.0
            en = (i0 + j) / 100.0
            pk = max(db[i0 + idx : i0 + j])
            bursts.append((st, en, pk))
        idx = j

    print(f"=== Bursts {t0:.2f} .. {t1:.2f} (thresh={args.thresh:.1f}dB, bridge={args.bridge:.2f}s, count={len(bursts)}) ===")
    for k, (st, en, pk) in enumerate(bursts):
        prev_end = bursts[k - 1][1] if k > 0 else t0
        gap_prev = st - prev_end
        g0 = max(0, int(round(prev_end * 100)))
        g1 = max(g0, int(round(st * 100)))
        if g1 > g0:
            gap_slice = db[g0:g1]
            gap_min, gap_max = min(gap_slice), max(gap_slice)
        else:
            gap_min, gap_max = -99.0, -99.0
        print(
            f"  [{k:03d}] {st:7.2f} -> {en:7.2f} (len {en - st:5.2f}s, pk {pk:5.1f}dB) "
            f"| prev_gap {gap_prev:5.2f}s (min {gap_min:5.1f}, max {gap_max:5.1f})"
        )


def cmd_validate_cuts(args):
    db, rate, total_frames, total_dur = load_rms_10ms(args.wav)
    cuts = json.loads(args.cuts.read_text(encoding="utf-8"))
    if not isinstance(cuts, list) or not cuts:
        raise ValueError("Expected a nonempty JSON array of [start, end] pairs")

    prev_frame = 0
    total_cut = 0.0
    warnings = 0
    for idx, cut in enumerate(cuts, 1):
        if (
            not isinstance(cut, list)
            or len(cut) != 2
            or not all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in cut)
        ):
            raise ValueError(f"Cut {idx} must be [start, end] of finite nonnegative numbers: {cut}")
        s, e = float(cut[0]), float(cut[1])
        sf, ef = round(s * rate), round(e * rate)
        if not (prev_frame <= sf < ef <= total_frames):
            raise ValueError(
                f"Cut {idx} [{s:.3f}, {e:.3f}] is out of bounds, empty, out of order, or overlaps previous cut"
            )
        prev_frame = ef
        total_cut += e - s

        is0 = max(0, min(len(db) - 1, int(round((s - 0.01) * 100))))
        is1 = min(len(db), is0 + 3)
        ie0 = max(0, min(len(db) - 1, int(round((e - 0.01) * 100))))
        ie1 = min(len(db), ie0 + 3)
        s_db = max(db[is0:is1]) if is1 > is0 else -99.0
        e_db = max(db[ie0:ie1]) if ie1 > ie0 else -99.0
        warn_flag = ""
        if s_db > args.quiet_db or e_db > args.quiet_db:
            warnings += 1
            warn_flag = f" [WARN > {args.quiet_db:.1f}dB]"
        print(f"[{idx:03d}] {s:7.3f} -> {e:7.3f} (-{e - s:6.3f}s) | s_db={s_db:5.1f} e_db={e_db:5.1f}{warn_flag}")

    print(
        f"Summary: {len(cuts)} cuts, removed {total_cut:.3f} s, "
        f"input {total_dur:.3f} s -> expected {total_dur - total_cut:.3f} s, warnings={warnings}"
    )


def absorb_isolated_clicks(quiet, db, max_click_db):
    """Mark isolated non-speech clicks inside long silences as quiet."""
    absorbed = []
    i = 0
    n = len(quiet)
    while i < n:
        if quiet[i]:
            i += 1
            continue
        start = i
        end = i
        while end < n:
            while end < n and not quiet[end]:
                end += 1
            look = end
            while look < n and (look - end) <= 10 and quiet[look]:
                look += 1
            if look < n and not quiet[look] and (look - start) <= 20:
                if max(db[start:look]) < max_click_db:
                    end = look
                    continue
            break
        dur_bins = end - start
        pk = max(db[start:end])
        left_q = 0
        k = start - 1
        while k >= 0 and quiet[k]:
            left_q += 1
            k -= 1
        right_q = 0
        k = end
        while k < n and quiet[k]:
            right_q += 1
            k += 1
        if dur_bins <= 12 and pk < max_click_db and left_q >= 25 and right_q >= 25:
            for k in range(start, end):
                quiet[k] = True
            absorbed.append((start / 100.0, end / 100.0, pk))
        i = end
    return absorbed


def cmd_pace_cuts(args):
    if args.target <= 0:
        raise ValueError("--target must be positive")
    if not (0.0 <= args.tail_ratio <= 1.0):
        raise ValueError("--tail-ratio must be between 0 and 1")

    db, rate, total_frames, total_dur = load_rms_10ms(args.wav)
    if not db:
        raise ValueError("Audio is shorter than 10 ms")

    quiet = [val <= args.thresh for val in db]
    absorbed = absorb_isolated_clicks(quiet, db, args.max_click_db)
    for a0, a1, pk in absorbed:
        print(f"Absorbed isolated non-speech blip {a0:.2f}->{a1:.2f}s (pk={pk:.1f}dB)")

    tail_pad = round(args.target * args.tail_ratio, 3)
    onset_pad = round(args.target - tail_pad, 3)
    safe_end = math.floor(total_frames * 1000.0 / rate) / 1000.0

    cuts = []
    total_trim = 0.0
    i = 0
    n = len(quiet)
    while i < n:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < n and quiet[j]:
            j += 1
        s0 = i / 100.0
        s1 = safe_end if j == n else j / 100.0
        length = s1 - s0
        if length > args.target + 0.005:
            if i == 0:
                if args.keep_ends:
                    i = j
                    continue
                c0 = 0.0
                c1 = round(s1 - args.target, 3)
            elif j == n:
                if args.keep_ends:
                    i = j
                    continue
                c0 = round(s0 + args.target, 3)
                c1 = safe_end
            else:
                c0 = round(s0 + tail_pad, 3)
                c1 = round(s1 - onset_pad, 3)

            if round(c1 * rate) > total_frames:
                c1 = safe_end
            if c0 >= c1:
                i = j
                continue
            if cuts and cuts[-1][1] > c0:
                raise ValueError(f"Overlapping pace cut at {c0:.3f}")

            b0 = max(0, min(len(db) - 1, int(c0 * 100)))
            b1 = max(b0 + 1, min(len(db), int(c1 * 100)))
            cut_pk = max(db[b0:b1])
            s_db = db[b0]
            e_db = db[b1 - 1]
            if cut_pk >= args.max_click_db:
                raise ValueError(f"Cut [{c0:.3f}, {c1:.3f}] peak {cut_pk:.1f}dB >= {args.max_click_db:.1f}dB")
            if s_db > args.thresh or e_db > args.thresh:
                raise ValueError(f"Cut [{c0:.3f}, {c1:.3f}] endpoints {s_db:.1f}/{e_db:.1f}dB > {args.thresh:.1f}dB")

            cuts.append([c0, c1])
            total_trim += c1 - c0
        i = j

    if not cuts:
        raise ValueError(f"No quiet intervals > {args.target:.3f}s found at {args.thresh:.1f}dB")

    args.out_cuts.write_text(json.dumps(cuts, indent=2) + "\n", encoding="utf-8")
    print(
        f"Generated {len(cuts)} silence cuts (target={args.target:.3f}s, "
        f"tail={tail_pad:.3f}s, onset={onset_pad:.3f}s), "
        f"trimmed {total_trim:.3f}s: {total_dur:.3f}s -> {total_dur - total_trim:.3f}s"
    )


def cmd_check_silences(args):
    db, _, _, total_dur = load_rms_10ms(args.wav)
    if not db:
        raise ValueError("Audio is shorter than 10 ms")

    quiet = [val <= args.thresh for val in db]
    gaps = []
    i = 0
    n = len(quiet)
    while i < n:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < n and quiet[j]:
            j += 1
        s0 = i / 100.0
        s1 = total_dur if j == n else j / 100.0
        gaps.append((s0, s1, s1 - s0))
        i = j

    lead = gaps[0][2] if gaps and gaps[0][0] == 0.0 else 0.0
    trail = gaps[-1][2] if gaps and abs(gaps[-1][1] - total_dur) < 0.02 else 0.0
    max_gap = max((g[2] for g in gaps), default=0.0)
    print(
        f"Duration: {total_dur:.3f}s | quiet intervals (<= {args.thresh:.1f}dB): {len(gaps)} | "
        f"leading={lead:.2f}s | trailing={trail:.2f}s | max_gap={max_gap:.2f}s"
    )
    if args.target is not None:
        limit = args.target + args.tolerance
        over = [g for g in gaps if g[2] > limit]
        print(f"Gaps > {limit:.2f}s: {len(over)}")
        for s0, s1, d in over[:20]:
            print(f"  {s0:7.2f} -> {s1:7.2f} ({d:.2f}s)")
        if over:
            sys.exit(2)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_bursts = sub.add_parser("bursts", help="List speech bursts and intervening quiet gaps")
    p_bursts.add_argument("wav", type=Path, help="Input 16-bit PCM WAV")
    p_bursts.add_argument("--start", type=float, default=0.0, help="Window start in seconds (default: 0.0)")
    p_bursts.add_argument("--end", type=float, default=None, help="Window end in seconds (default: end of file)")
    p_bursts.add_argument("--thresh", type=float, default=-45.0, help="Speech threshold in dBFS (default: -45.0)")
    p_bursts.add_argument("--bridge", type=float, default=0.14, help="Bridge internal dips up to N s (default: 0.14)")
    p_bursts.set_defaults(func=cmd_bursts)

    p_val = sub.add_parser("validate-cuts", help="Validate cuts.json order, bounds, and endpoint quietness")
    p_val.add_argument("wav", type=Path, help="Input 16-bit PCM WAV")
    p_val.add_argument("cuts", type=Path, help="JSON array of [start, end] cuts")
    p_val.add_argument("--quiet-db", type=float, default=-44.0, help="Warn if endpoint RMS > dBFS (default: -44.0)")
    p_val.set_defaults(func=cmd_validate_cuts)

    p_pace = sub.add_parser("pace-cuts", help="Generate cuts.json trimming silences > target down to target")
    p_pace.add_argument("wav", type=Path, help="Input 16-bit PCM WAV")
    p_pace.add_argument("out_cuts", type=Path, help="Output JSON path")
    p_pace.add_argument("--target", type=float, required=True, help="Target silence length in seconds (e.g. 0.26)")
    p_pace.add_argument("--thresh", type=float, default=-48.0, help="Quiet threshold in dBFS (default: -48.0)")
    p_pace.add_argument(
        "--tail-ratio",
        type=float,
        default=0.54,
        help="Fraction of target silence kept after previous word tail (default: 0.54)",
    )
    p_pace.add_argument("--keep-ends", action="store_true", help="Do not trim leading or trailing silence")
    p_pace.add_argument(
        "--max-click-db",
        type=float,
        default=-38.0,
        help="Safety ceiling for non-speech clicks absorbed/cut (default: -38.0)",
    )
    p_pace.set_defaults(func=cmd_pace_cuts)

    p_chk = sub.add_parser("check-silences", help="Verify silence durations in rendered WAV")
    p_chk.add_argument("wav", type=Path, help="Rendered 16-bit PCM WAV")
    p_chk.add_argument("--thresh", type=float, default=-48.0, help="Quiet threshold in dBFS (default: -48.0)")
    p_chk.add_argument("--target", type=float, default=None, help="Fail if any gap > target + tolerance")
    p_chk.add_argument("--tolerance", type=float, default=0.02, help="Allowed tolerance in seconds (default: 0.02)")
    p_chk.set_defaults(func=cmd_check_silences)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except (OSError, ValueError, wave.Error, json.JSONDecodeError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
