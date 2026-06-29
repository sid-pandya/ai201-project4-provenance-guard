# Provenance Guard

Provenance Guard answers one deceptively hard question about a piece of writing: *did a person
write this, or did a model?*

I didn't try to pretend that's a solved problem, because it isn't. So this isn't a yes/no
detector. It's a backend that reads two very different kinds of evidence, reports how sure (or
unsure) it actually is, shows the reader a plain-language label, and — the part I cared most
about — gives a creator a way to push back when the call is wrong. Every decision ends up in an
audit log.

One bias is deliberate. The system would rather say *"I can't tell"* than wrongly brand a
human's work as AI. On a writing platform that second mistake is the expensive one, so the
whole confidence design leans away from it.

> Design rationale (signals, thresholds, label text, edge cases) lives in
> [`planning.md`](planning.md), written before implementation.

---

## Setup & Run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Add your free Groq key (https://console.groq.com/keys) to .env:
echo "GROQ_API_KEY=your_key_here" > .env

python app.py          # serves on http://127.0.0.1:5000
```

Stack: **Flask** (API) · **Groq** `llama-3.3-70b-versatile` (semantic signal) · pure-Python
**stylometrics** (structural signal) · **Flask-Limiter** (rate limiting) · **SQLite**
(submissions + audit log).

---

## Architecture overview — the path a submission takes

```
POST /submit {text, creator_id}
        │
        ▼
  Flask Rate Limiter  ── 10/min; 100/day per IP (429 if exceeded)
        │
        ▼
   app.py router  ── validates body, mints a content_id (UUID)
        │
        ▼
   detector.classify(text)
        ├─ Signal 1  groq_signal(text)        → P(AI) 0.0–1.0   (semantic)
        ├─ Signal 2  stylometric_signal(text) → 0.0–1.0          (structural: TTR + SLV)
        ├─ combine   0.60·groq + 0.40·stylo   → combined_score (= confidence)
        └─ calibrate combined_score           → attribution + transparency label
        │
        ▼
   audit.record_submission()  ── INSERT into submissions + audit_log (SQLite)
        │
        ▼
   JSON response { content_id, attribution, confidence, signals, label, status }
```

Walking it through: a piece of text hits both signals, their scores get fused into one
`combined_score`, and that number decides which of three states it lands in — `likely_human`,
`uncertain`, or `likely_ai`. The matching label is attached, the whole decision is written to
the audit log, and the structured result goes back to the caller. Appeals take a shorter path:
`POST /appeal` flips a content's status to `under_review` and drops an appeal entry into the
same log, right next to the verdict it's contesting. (Full diagram and appeal flow live in
[`planning.md`](planning.md#architecture).)

### API

| Method & path | Body | Returns |
|---|---|---|
| `POST /submit` | `{text, creator_id}` | `content_id`, `attribution`, `confidence`, `signals`, `label`, `status` (rate-limited) |
| `POST /appeal` | `{content_id, creator_reasoning}` | confirmation; status → `under_review` |
| `GET /log` | `?limit=N` | `{entries: [...]}` recent audit entries (newest first) |
| `GET /health` | — | liveness check |

---

## Detection signals

The pipeline uses **two genuinely independent signals** — one semantic, one structural — so
their combination is more informative than either alone.

### Signal 1 — Semantic: Groq LLM (`llama-3.3-70b-versatile`)
- **Measures:** holistic narrative flow, emotional resonance, idiomatic phrasing, intentional
  voice — the gestalt a human reader notices.
- **Why:** a large model has read enough human and machine text to judge coherence and "voice"
  that no single statistic captures.
- **Output:** a float `0.0` (definitely human) → `1.0` (definitely AI). The prompt forces JSON
  output; on any API or parse error we fall back to a **neutral `0.5`** (fail-safe, never
  fail-toward-accusation).
- **What it misses:** formulaic human writing (legal disclaimers, technical docs, corporate
  press releases) lacks idiosyncrasy and scores artificially high for AI. The model is also
  **non-deterministic** even at `temperature=0` — across runs the same clear-AI sample returned
  `0.80` and `0.90`, which is exactly why we never rely on it alone.

### Signal 2 — Structural: Stylometric heuristics (pure Python)
- **Measures:** **Type-Token Ratio (TTR)** = vocabulary diversity (`unique words / total
  words`), and **Sentence-Length Variance** as coefficient of variation (`stdev/mean` of
  sentence word-counts) = rhythmic "burstiness".
- **Why:** AI prose tends to be statistically uniform — even sentence lengths, moderate
  vocabulary churn — whereas human writing is bursty and uneven. These are computable with no
  external dependencies and are fully transparent (the exact TTR/CV land in the audit log).
- **Output:** each metric is normalized to an AI sub-score and averaged into one `0.0–1.0`
  value. Lower diversity and lower variance push toward AI. Samples under 12 words / 2
  sentences **abstain to `0.5`** because the statistics are unreliable on tiny inputs.
- **What it misses:** avant-garde poetry, highly repetitive prose, or bulleted lists are
  structurally uniform and read as AI even when human (see *Known limitations*). TTR is also
  length-confounded — long human essays naturally have lower TTR.

---

## Confidence scoring

Both signals output a `0–1` score. They are fused with a fixed weighted ensemble that trusts
the semantic signal slightly more:

```
combined_score = (groq_score * 0.60) + (stylometric_score * 0.40)
```

`combined_score` **is** the reported `confidence` — read as the system's estimated probability
that the text is AI-generated (`0.0` = certainly human, `1.0` = certainly AI). It maps to three
calibrated states:

| `combined_score` | state (`attribution`) | meaning to a reader |
|---|---|---|
| `0.00 – 0.45` | `likely_human` | confident it's human |
| `0.46 – 0.74` | `uncertain` | genuinely can't tell — **widest band on purpose** |
| `0.75 – 1.00` | `likely_ai` | confident it's AI |

**This is not a binary flip at 0.5.** A `0.51` lands in *uncertain* and shows the "Mixed
Attribution Signals" label; a `0.95` lands in *likely_ai* and shows a completely different
label. The uncertain band is the widest (`0.46–0.74`) precisely to absorb the false-positive
asymmetry — we only commit to "AI" when the evidence is strong (`≥ 0.75`).

### How I validated it's meaningful

I built [`test_scoring.py`](test_scoring.py), a calibration harness that runs deliberately
chosen inputs (clear AI, clear human, two borderline cases from the spec, plus a repetitive
poem) and prints each signal score, the combined score, and the attribution. Calibration runs
confirmed the score separates clear cases and keeps borderline content honest:

```
sample                                   groq  stylo  combo  attribution
------------------------------------------------------------------------------
Clear AI (repetitive SEO)                0.90   0.70   0.82  likely_ai
Clear AI (uniform listicle)              0.90   0.50   0.74  uncertain
Clear AI (short, formal)                 0.80   0.19   0.56  uncertain
Borderline: formal human writing         0.80   0.33   0.61  uncertain
Edge case: repetitive simple poem        0.80   0.66   0.75  uncertain
Borderline: lightly edited AI output     0.70   0.19   0.49  uncertain
Clear human (casual)                     0.20   0.00   0.12  likely_human
------------------------------------------------------------------------------
```

A key, honest finding from calibration: **clear-AI text often lands in the *uncertain* band**,
not *likely_ai*. Short, lexically-diverse AI prose doesn't trip the structural signal, so with
the conservative `0.75` AI floor the system declines to accuse — which is the intended
false-positive-averse behavior. Only text strong on *both* axes (LLM-detectable **and**
structurally repetitive) reaches `likely_ai`.

### Two example submissions with noticeably different confidence

Both captured live from `POST /submit`:

**High-confidence case — `confidence = 0.822` → `likely_ai`**
```json
{
  "content_id": "0c4995b0-c831-45ae-9b08-8fe2fc3da781",
  "attribution": "likely_ai",
  "confidence": 0.822,
  "signals": { "groq_score": 0.9, "stylometric_score": 0.705 },
  "label": "🤖 AI-Assisted Content: Structural and semantic analysis indicates a high likelihood that this text was generated using artificial intelligence tools.",
  "status": "classified"
}
```
(Input: a repetitive "healthy lifestyle" SEO paragraph — uniform sentence lengths, heavy
lexical repetition. Both signals agree.)

**Lower-confidence case — `confidence = 0.4946` → `uncertain`**
```json
{
  "content_id": "7a35afb4-b40b-4bbf-b334-3b3f2cb361ec",
  "attribution": "uncertain",
  "confidence": 0.4946,
  "signals": { "groq_score": 0.7, "stylometric_score": 0.1866 },
  "label": "⚖️ Mixed Attribution Signals: This content displays stylistic overlap with both human writing and AI generation. No definitive attribution can be determined.",
  "status": "classified"
}
```
(Input: the spec's "lightly edited AI output" about remote work — the LLM leans AI, the
structure reads human, so the system honestly reports uncertainty.)

For contrast, the casual human "ramen review" scored `confidence = 0.12` → `likely_human`
(`groq 0.20`, `stylo 0.00`). The three cases (`0.12`, `0.49`, `0.82`) span all three labels.

---

## Transparency label

The label is the plain-language verdict shown to a reader. There are exactly three variants,
chosen by `attribution`. The confidence level is made meaningful **qualitatively** — each label
communicates a different degree of certainty in plain words, framed as *context, not
accusation* (the uncertain variant makes no claim at all, and AI/uncertain verdicts can be
appealed). The exact text the system renders:

| Variant (state) | Exact label text |
|---|---|
| **High-confidence human** (`likely_human`) | `🛡️ Verified Human Origin: Our multi-signal analysis indicates this content was authentically written by a human creator.` |
| **Uncertain** (`uncertain`) | `⚖️ Mixed Attribution Signals: This content displays stylistic overlap with both human writing and AI generation. No definitive attribution can be determined.` |
| **High-confidence AI** (`likely_ai`) | `🤖 AI-Assisted Content: Structural and semantic analysis indicates a high likelihood that this text was generated using artificial intelligence tools.` |

All three are reachable in practice (confirmed via the three example confidences above:
`0.12`, `0.49`, `0.82`).

---

## Appeals workflow

A creator who believes a classification is wrong can contest it.

- **Endpoint:** `POST /appeal` with `{content_id, creator_reasoning}`.
- **Eligibility:** only `likely_ai` or `uncertain` content can be appealed — a `likely_human`
  verdict has nothing to contest (rejected with `409`).
- **On a valid appeal:** the submission's status flips `classified → under_review`, the
  reasoning is stored, and an `appeal` audit entry is appended carrying the **original
  decision** (confidence + both signal scores) so the appeal sits beside the verdict it
  contests. A duplicate appeal returns `409`; an unknown `content_id` returns `404`.
- **Reviewer view:** a human moderator reads the original text, the combined confidence, the
  individual signal breakdown, and the creator's defense side-by-side via `GET /log`. (No
  automated re-classification — a human decides.)

Captured live:
```
$ curl -X POST .../appeal -d '{"content_id":"0c4995b0-...","creator_reasoning":"I wrote this
  myself... English is my second language so my style may read as more uniform and formal."}'
{ "content_id": "0c4995b0-...", "status": "under_review",
  "message": "Appeal received. This content is now under human review." }

$ curl -X POST .../appeal -d '{"content_id":"<a likely_human id>", ...}'
409  { "error": "This content was classified as likely human-written; there is no AI
       attribution to appeal." }
```

---

## Rate limiting

Applied to `POST /submit` via Flask-Limiter (in-memory storage), keyed on client IP:

```python
@limiter.limit("10 per minute;100 per day")
```

**Reasoning for these specific values** — modeled on realistic usage of a writing platform,
not arbitrary:
- **10 / minute** — a genuine creator submits a handful of pieces per session and may re-submit
  a few times while editing; 10/min comfortably covers that burst. A script trying to flood the
  classifier (each call costs a Groq request) is throttled almost immediately. (Tuning lever: a
  platform with a "check every paragraph" editor might raise this; a stricter anti-abuse posture
  would lower it.)
- **100 / day** — caps sustained abuse from a single IP at ~100 classifications/day while
  staying generous for even a prolific author. It bounds daily Groq cost per IP and limits how
  much a determined adversary can probe the detector to reverse-engineer it.

**Evidence** — 12 rapid requests (limit is 10/min):
```
request 1  -> 200      request 7  -> 200
request 2  -> 200      request 8  -> 200
request 3  -> 200      request 9  -> 200
request 4  -> 200      request 10 -> 200
request 5  -> 200      request 11 -> 429
request 6  -> 200      request 12 -> 429
```
429 body: `{"error":"Rate limit exceeded. Please slow down.","limit":"10 per 1 minute"}`

---

## Audit log

Every attribution decision **and** every appeal is captured as a structured row in SQLite
(`provenance_guard.db`, table `audit_log`), surfaced as JSON via `GET /log`. Each entry records
the timestamp, content & creator ids, event type, attribution, combined confidence, **both
individual signal scores**, status, any appeal reasoning, and a `details` blob with the full
stylometric breakdown and the weights/thresholds used.

Sample from `GET /log` (showing a `classified` entry and the matching `appeal` entry):

```json
{
  "entries": [
    {
      "id": 5,
      "event_type": "appeal",
      "content_id": "0c4995b0-c831-45ae-9b08-8fe2fc3da781",
      "creator_id": "seo-bot-1",
      "timestamp": "2026-06-29T05:17:09.817070+00:00",
      "attribution": "likely_ai",
      "confidence": 0.822,
      "groq_score": 0.9,
      "stylometric_score": 0.705,
      "status": "under_review",
      "appeal_reasoning": "I wrote this myself from personal experience. English is my second language so my style may read as more uniform and formal than a native speaker.",
      "details": { "original_attribution": "likely_ai", "original_confidence": 0.822, "original_status": "classified" }
    },
    {
      "id": 4,
      "event_type": "classified",
      "content_id": "0c4995b0-c831-45ae-9b08-8fe2fc3da781",
      "creator_id": "seo-bot-1",
      "timestamp": "2026-06-29T05:16:49.555073+00:00",
      "attribution": "likely_ai",
      "confidence": 0.822,
      "groq_score": 0.9,
      "stylometric_score": 0.705,
      "status": "classified",
      "appeal_reasoning": null,
      "details": { "stylometric_breakdown": { "ttr": 0.597, "cv": 0.0761, "ttr_ai": 0.41, "slv_ai": 1.0, "word_count": 67, "sentence_count": 7 }, "thresholds": { "ai_floor": 0.75, "human_ceiling": 0.45 }, "weights": { "groq": 0.6, "stylometric": 0.4 } }
    },
    {
      "id": 3,
      "event_type": "classified",
      "content_id": "7a35afb4-b40b-4bbf-b334-3b3f2cb361ec",
      "creator_id": "writer-sam",
      "timestamp": "2026-06-29T05:16:22.115879+00:00",
      "attribution": "uncertain",
      "confidence": 0.4946,
      "groq_score": 0.7,
      "stylometric_score": 0.1866,
      "status": "classified",
      "appeal_reasoning": null,
      "details": { "stylometric_breakdown": { "ttr": 0.8974, "cv": 0.382, "ttr_ai": 0.0, "slv_ai": 0.3732, "word_count": 39, "sentence_count": 3 }, "thresholds": { "ai_floor": 0.75, "human_ceiling": 0.45 }, "weights": { "groq": 0.6, "stylometric": 0.4 } }
    },
    {
      "id": 2,
      "event_type": "classified",
      "content_id": "6aa3e8c2-e439-40ff-83c5-d645df7e7003",
      "creator_id": "foodie-jane",
      "timestamp": "2026-06-29T05:16:21.614415+00:00",
      "attribution": "likely_human",
      "confidence": 0.12,
      "groq_score": 0.2,
      "stylometric_score": 0.0,
      "status": "classified",
      "appeal_reasoning": null,
      "details": { "stylometric_breakdown": { "ttr": 0.8727, "cv": 0.6112, "ttr_ai": 0.0, "slv_ai": 0.0, "word_count": 55, "sentence_count": 5 }, "thresholds": { "ai_floor": 0.75, "human_ceiling": 0.45 }, "weights": { "groq": 0.6, "stylometric": 0.4 } }
    }
  ]
}
```

---

## Known limitations

I'll be straight about where this falls down. Perfect AI detection isn't a thing, and a system
that pretends otherwise is the dangerous kind — so here's what mine gets wrong and why.

1. **Hemingway-style minimalist human fiction is misclassified toward AI.** Short, punchy,
   deliberately uniform sentences produce a *low* sentence-length variance — the exact
   structural fingerprint our stylometric signal reads as AI (`slv_ai → 1.0`). A human author
   with a terse, controlled style is penalized by a property of the **SLV metric itself**, not
   by a data gap. The semantic signal is the only counterweight, and on short samples it's
   unreliable too. The mitigation is the wide uncertain band + the appeal path, not a claim of
   correctness.
2. **Dry legal / corporate / technical copy risks a false positive.** A human writing a
   terms-of-service update has low vocabulary diversity (low TTR → `ttr_ai` high) *and* highly
   predictable semantics (the LLM leans AI), so both signals push the same way. The `0.46–0.74`
   uncertain buffer catches most of these, but the genre is a structural weak spot.
3. **The LLM signal is non-deterministic and gameable.** It returned different scores for
   identical input across runs, and lightly editing AI output (adding a typo, varying a
   sentence) can pull it under the threshold. This is why it's only 60% of the verdict and why
   no result is treated as final.

---

## Spec reflection

- **How the spec helped:** writing the exact thresholds (`0.45 / 0.75`), the `0.60/0.40`
  weighting, and the *verbatim* label text in `planning.md` *before* coding turned
  `generate_label()` and the calibration into near-mechanical translations of the spec —
  there was no "what should 0.6 mean?" ambiguity to resolve mid-implementation, because the
  spec had already decided that the wide uncertain band encodes the false-positive asymmetry.
- **How the implementation diverged:** the spec's table maps `combined_score` straight to a
  state and reads as if clear-AI text will land in `likely_ai`. Calibration proved otherwise —
  with a conservative structural signal, clear-AI prose frequently lands in `uncertain` (e.g.
  the "uniform listicle" at `0.74`). I kept the spec's thresholds unchanged (weakening them
  would defeat the false-positive-averse goal) and instead **documented the honest behavior**:
  the system reaches `likely_ai` only when both signals agree strongly. I also added two things
  the spec didn't number — a short-text "abstain to 0.5" guard in the stylometric signal
  (unstable stats on tiny inputs) and `409` handling for ineligible/duplicate appeals.

---

## AI usage

This project was built with AI assistance (Claude). Specific instances of what I directed and
what I revised or overrode:

1. **Detection pipeline + calibration.** I directed the AI to implement `detector.py` from the
   `planning.md` signal definitions. Its first stylometric normalization constants were too
   lenient — a calibration run showed **no input could reach `likely_ai`** (clear-AI samples
   capped at `0.71`). I overrode the instinct to weaken the `0.75` threshold (which would have
   undermined the design) and instead drove the AI to add a genuinely uniform/repetitive test
   sample, proving the band is reachable for the right kind of text and documenting that
   clear-but-diverse AI honestly lands in `uncertain`.
2. **Groq signal robustness.** The AI's initial Groq call didn't constrain the output format,
   risking unparseable model responses. I revised it to force JSON mode
   (`response_format={"type": "json_object"}`) with a strict schema **and** a fail-safe `0.5`
   fallback on any error — so a flaky API never silently defaults toward accusing a human.
3. **Appeal endpoint hardening.** The AI generated a basic `/appeal` that updated status and
   logged. I added the eligibility rule (block appeals on `likely_human` content) and a
   duplicate-appeal guard, both returning `409`, so the workflow can't be abused or produce
   nonsensical "appealing a human verdict" states.

---

## Deferred — stretch features

Not implemented in this required build; the architecture leaves room for each (see
[`planning.md`](planning.md#deferred--stretch-features-future-phase)): ensemble of 3+ signals,
an analytics dashboard over the audit log, a provenance certificate, and multi-modal support.
