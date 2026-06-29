"""
test_scoring.py — calibration harness for the detection pipeline.

Runs a set of deliberately chosen inputs through both signals and prints the
per-signal scores, the combined confidence, and the calibrated attribution so we
can confirm the scoring is meaningful (clear AI vs clear human land in different
bands; borderline cases land in the uncertain buffer).

Usage:  python test_scoring.py
Requires GROQ_API_KEY in the environment (loaded from .env).
"""

from dotenv import load_dotenv

load_dotenv()

import detector  # noqa: E402  (import after env is loaded)

SAMPLES = [
    (
        "Clear AI (short, formal)",
        "Artificial intelligence represents a transformative paradigm shift in modern "
        "society. It is important to note that while the benefits of AI are numerous, it "
        "is equally essential to consider the ethical implications. Furthermore, "
        "stakeholders across various sectors must collaborate to ensure responsible "
        "deployment.",
    ),
    (
        "Clear AI (longer, uniform)",
        "Effective time management is a cornerstone of personal productivity. By "
        "establishing clear priorities, individuals can allocate their resources more "
        "efficiently. Moreover, breaking large tasks into smaller components helps "
        "maintain steady progress. It is important to recognize that consistency yields "
        "compounding benefits over time. In addition, regular reflection allows one to "
        "identify areas for improvement. Ultimately, a structured approach fosters both "
        "achievement and well-being across professional and personal domains.",
    ),
    (
        "Clear AI (uniform listicle)",
        "In today's fast-paced world, productivity is more important than ever. There are "
        "many simple ways to improve your productivity every single day. First, you should "
        "always make a clear plan for your daily tasks. Second, you should always take "
        "regular breaks to stay focused and sharp. Third, you should always review your "
        "progress at the end. These simple steps will help you become more productive "
        "over time.",
    ),
    (
        "Clear AI (repetitive SEO)",
        "Maintaining a healthy lifestyle is essential for everyone today. A healthy "
        "lifestyle improves your body and your mind. Eating healthy food gives your body "
        "the energy it needs. Drinking enough water keeps your body strong and healthy. "
        "Getting enough sleep helps your mind stay sharp and focused. Doing regular "
        "exercise keeps your heart strong and healthy. A healthy lifestyle is a choice "
        "that everyone can make today.",
    ),
    (
        "Clear human (casual)",
        "ok so i finally tried that new ramen place downtown and honestly? underwhelming. "
        "the broth was fine but they put WAY too much sodium in it and i was thirsty for "
        "like three hours after. my friend got the spicy version and said it was better. "
        "probably won't go back unless someone drags me there",
    ),
    (
        "Borderline: formal human writing",
        "The relationship between monetary policy and asset price inflation has been "
        "extensively studied in the literature. Central banks face a fundamental tension "
        "between their mandate for price stability and the unintended consequences of "
        "prolonged low interest rates on equity and real estate valuations.",
    ),
    (
        "Borderline: lightly edited AI output",
        "I've been thinking a lot about remote work lately. There are genuine tradeoffs — "
        "flexibility and no commute on one side, isolation and blurred work-life "
        "boundaries on the other. Studies show productivity varies widely by individual "
        "and role type.",
    ),
    (
        "Edge case: repetitive simple poem (human)",
        "The rain falls down. The rain falls slow. The rain falls soft upon the ground. "
        "The wind blows cold. The wind blows low. The wind blows through the empty town.",
    ),
]


def main():
    print(f"{'sample':<38} {'groq':>6} {'stylo':>6} {'combo':>6}  attribution")
    print("-" * 78)
    for name, text in SAMPLES:
        d = detector.classify(text)
        print(
            f"{name:<38} {d['groq_score']:>6.2f} {d['stylometric_score']:>6.2f} "
            f"{d['confidence']:>6.2f}  {d['attribution']}"
        )
    print("-" * 78)
    print("Bands:  <=0.45 likely_human   0.46-0.74 uncertain   >=0.75 likely_ai")


if __name__ == "__main__":
    main()
