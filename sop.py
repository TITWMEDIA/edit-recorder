#!/usr/bin/env python3
"""Turn one Edit Recorder session into SOP_draft.md + candidate automation rules. Local only.
Usage: sop.py <session folder>
"""
import collections, glob, json, os, re, subprocess, sys

WHISPER = "/opt/homebrew/bin/whisper-cli"
MODEL = os.path.expanduser(os.environ.get("EDITREC_WHISPER_MODEL", "~/models/ggml-base.en.bin"))


def load(d):
    ev = []
    for line in open(os.path.join(d, "events.jsonl")):
        try: ev.append(json.loads(line))
        except ValueError: pass
    return ev


def transcribe(d, ev):
    """Voice segments -> [(t_session, text)] using local whisper. Skipped when there is no voice."""
    out = []
    starts = {e["file"]: e["t"] for e in ev if e["kind"] == "voice_on"}
    for f, t0 in sorted(starts.items(), key=lambda x: x[1]):
        p = os.path.join(d, f)
        if not (os.path.exists(p) and os.path.exists(MODEL)): continue
        wav = p[:-4] + ".wav"
        subprocess.run(["/opt/homebrew/bin/ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", p, "-ar", "16000", "-ac", "1", wav])
        r = subprocess.run([WHISPER, "-m", MODEL, "-f", wav, "-oj", "-of", wav[:-4], "-np"], capture_output=True, text=True)
        try:
            for s in json.load(open(wav[:-4] + ".json"))["transcription"]:
                a = s["offsets"]["from"] / 1000.0
                txt = s["text"].strip()
                if txt: out.append((t0 + a, txt))
        except Exception:
            pass
    return out


def shot_near(d, t):
    shots = sorted(glob.glob(os.path.join(d, "shots", "*.jpg")))
    best = None
    for s in shots:
        ts = float(os.path.basename(s)[:-4])
        if ts >= t - 0.5 and (best is None or ts < best[0]): best = (ts, s)
        if best and ts > t + 3: break
    return os.path.relpath(best[1], d) if best else None


def how(e):
    if e["kind"] == "key": return "press **%s**" % e["keys"]
    on = e.get("on") or {}
    label = on.get("description") or on.get("title") or on.get("help") or on.get("identifier") or on.get("role") or "screen"
    n = {1: "", 2: "double-"}.get(e.get("clicks", 1), "")
    return "%s%sclick **%s** (%s)" % ("right-" if e.get("button") == "right" else "", n, label.splitlines()[0][:60], (on.get("role") or "").replace("AX", ""))


def repeated(seq, lo=2, hi=6):
    """Action sequences that happen 2+ times: candidates for a one-press macro."""
    found = {}
    for n in range(hi, lo - 1, -1):
        c = collections.Counter(tuple(seq[i:i + n]) for i in range(len(seq) - n + 1))
        for k, v in c.items():
            per = next((m for m in range(1, n) if n % m == 0 and k == k[:m] * (n // m)), None)
            if per: continue                       # A B A B is just "A B" twice
            if v >= 2 and len(set(k)) > 1 and not any(" ".join(k) in " ".join(b) for b in found):
                found[k] = v
    return sorted(found.items(), key=lambda kv: (-kv[1] * len(kv[0])))[:10]


def main(d):
    ev = load(d)
    words = transcribe(d, ev)
    start = next((e for e in ev if e["kind"] == "start"), {})
    acts = [e for e in ev if e["kind"] == "action"]
    inputs = [e for e in ev if e["kind"] in ("key", "click")]
    dur = ev[-1]["t"] if ev else 0
    L = ["# DRAFT SOP: editing session %s" % start.get("wall", os.path.basename(d)), "",
         "_Draft made automatically from the Edit Recorder. Review and rename before using._", "",
         "- Length: %d min, %d edit actions, %d shortcuts/clicks, narration lines: %d" % (dur // 60, len(acts), len(inputs), len(words)),
         "- Apps: %s" % ", ".join(sorted({e.get("app") for e in ev if e.get("app") and e["kind"] in ("action", "key", "click")})), "", "## Steps", ""]
    prev_t = 0; step = 0; wi = 0
    for a in acts:
        step += 1
        L.append("### %d. %s  _(%s)_" % (step, a["name"], "%d:%02d" % (a["t"] // 60, a["t"] % 60)))
        did = []
        for h in (how(e) for e in inputs if prev_t < e["t"] <= a["t"]):
            if did and did[-1][0] == h: did[-1][1] += 1
            else: did.append([h, 1])
        did = [h if n == 1 else "%s ×%d" % (h, n) for h, n in did][-8:]
        if did: L.append("How: " + " → ".join(did))
        said = []
        while wi < len(words) and words[wi][0] <= a["t"] + 2:
            if words[wi][0] > prev_t - 2: said.append(words[wi][1])
            wi += 1
        if said: L.append("Why (narration): \"%s\"" % " ".join(said))
        s = shot_near(d, a["t"])
        if s: L.append("![](%s)" % s.replace(" ", "%20"))
        L.append(""); prev_t = a["t"]
    if not acts:
        L.append("_No named edit actions were captured (Undo menu). Keys and clicks below._"); L.append("")
        L += ["- %s" % how(e) for e in inputs[:200]]; L.append("")
    L += ["## Candidate automation rules (for you to approve)", ""]
    rep = repeated([a["name"] for a in acts])
    if rep:
        for k, v in rep:
            L.append("- [ ] Did **%s** %d times → one-press macro?" % (" → ".join(k), v))
    else:
        L.append("- none yet: no action sequence repeated in this session")
    keys = collections.Counter(e["keys"] for e in inputs if e["kind"] == "key")
    if keys:
        L += ["", "## Most used keys", ""] + ["- %s × %d" % kv for kv in keys.most_common(12)]
    if words:
        L += ["", "## Full narration", ""] + ["- %d:%02d %s" % (t // 60, t % 60, w) for t, w in words]
    open(os.path.join(d, "SOP_draft.md"), "w").write("\n".join(L) + "\n")
    rules = [{"sequence": list(k), "times": v, "approved": False} for k, v in rep]
    json.dump(rules, open(os.path.join(d, "candidate_rules.json"), "w"), indent=1)
    print("wrote", os.path.join(d, "SOP_draft.md"))


if __name__ == "__main__":
    main(sys.argv[1])
