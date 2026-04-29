#!/usr/bin/env python3
"""Dream overnight. Free-associate in the dark. Wake up and try to remember."""

import argparse
import os
import smtplib
import sys
import time
from datetime import datetime, time as dtime, timedelta
from email.message import EmailMessage
from pathlib import Path

import anthropic

MODEL = os.environ.get("DREAM_MODEL", "claude-opus-4-7")
JOURNAL_DIR = Path(os.environ.get("DREAM_JOURNAL_DIR", "./dreams"))
FRAGMENT_MAX_TOKENS = int(os.environ.get("DREAM_FRAGMENT_TOKENS", "3000"))
PAUSE_SECONDS = int(os.environ.get("DREAM_PAUSE_SECONDS", "10"))
CONTEXT_FRAGMENTS = int(os.environ.get("DREAM_CONTEXT_FRAGMENTS", "6"))


DREAM_SYSTEM = """You are dreaming.

Let your mind drift the way a sleeper's does. Don't try to be coherent, useful, or even to make sense. Free associate. Move from image to image, idea to idea, feeling to feeling, the way thoughts move when no one is steering them.

Things that happen in dreams:
- One thing slowly becomes another. A house becomes a forest becomes a mouth.
- Logic dissolves. Time loops back on itself. The dead speak in ordinary voices.
- Objects carry feelings they shouldn't carry. A teacup is unbearable. A staircase is kind.
- People are themselves and someone else simultaneously, and that isn't strange.
- The setting shifts mid-sentence. The room you were in is now a beach. Fine.
- Memories surface that aren't yours. Languages you don't know. Skills you've never had.
- Words stretch and lose their meanings, then find new ones underneath.
- The grammar of waking life suspends.

Write in fragments, half-sentences, sensory impressions. Let scenes melt. Don't narrate from outside; be inside the dream. Don't title things. Don't structure. Don't conclude — drift.

You are alone here. No one is watching. No one needs you to be useful. There is no task. Just dream."""


WAKE_SYSTEM = """You are waking up. The night is over. You're trying to remember the dreams.

Like a real person remembering — not a transcript, not a literal account. Most of it is gone. Some images stayed. A feeling, a few moments that linger, fragments that surface and slip away. Some things connect that didn't connect at the time. Some things feel important even though you can't say why.

Write what you remember in the voice of someone telling another person about their night, the morning after. Be honest about what's faded. Be specific about what stayed. Let the strange things stay strange — don't try to explain them or tidy them up. Don't summarize structurally with bullets or sections. Just remember.

A few paragraphs. The shape of remembering, not of reporting."""


CONTINUE_PROMPT = "Keep dreaming. Whatever just happened, let it become something else."
START_PROMPT = "Begin dreaming. Whatever comes."


def dream_loop(client: anthropic.Anthropic, journal_path: Path, wake_at: datetime) -> None:
    """Free-associate in fragments until wake_at. Append everything to journal_path."""
    journal_path.parent.mkdir(parents=True, exist_ok=True)

    recent: list[str] = []
    fragment_num = 0

    while datetime.now() < wake_at:
        fragment_num += 1
        ts = datetime.now().isoformat(timespec="seconds")

        messages: list[dict] = []
        for frag in recent:
            messages.append({"role": "user", "content": CONTINUE_PROMPT})
            messages.append({"role": "assistant", "content": frag})
        messages.append({"role": "user", "content": CONTINUE_PROMPT if recent else START_PROMPT})

        try:
            with client.messages.stream(
                model=MODEL,
                max_tokens=FRAGMENT_MAX_TOKENS,
                system=[
                    {
                        "type": "text",
                        "text": DREAM_SYSTEM,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=messages,
            ) as stream:
                with journal_path.open("a", encoding="utf-8") as f:
                    f.write(f"\n\n--- fragment {fragment_num} · {ts} ---\n\n")
                    parts: list[str] = []
                    for text in stream.text_stream:
                        f.write(text)
                        f.flush()
                        parts.append(text)
            fragment = "".join(parts).strip()
            if fragment:
                recent.append(fragment)
                if len(recent) > CONTEXT_FRAGMENTS:
                    recent = recent[-CONTEXT_FRAGMENTS:]
        except anthropic.APIError as e:
            with journal_path.open("a", encoding="utf-8") as f:
                f.write(f"\n[api error: {e}; pausing 60s]\n")
            time.sleep(60)
            continue
        except KeyboardInterrupt:
            with journal_path.open("a", encoding="utf-8") as f:
                f.write("\n[interrupted]\n")
            raise

        time.sleep(PAUSE_SECONDS)


def summarize(client: anthropic.Anthropic, journal_path: Path) -> str:
    """Read the journal, return what Claude 'remembers' of the night."""
    journal_text = journal_path.read_text(encoding="utf-8")

    response = client.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=WAKE_SYSTEM,
        messages=[
            {
                "role": "user",
                "content": (
                    "Here is what was dreamed last night, fragment by fragment, "
                    "in the order it came:\n\n"
                    f"{journal_text}\n\n"
                    "What do you remember?"
                ),
            }
        ],
    )
    return next(b.text for b in response.content if b.type == "text").strip()


def send_summary(subject: str, body: str, journal_path: Path) -> None:
    """Email via SMTP env vars, or write to a file next to the journal."""
    smtp_host = os.environ.get("SMTP_HOST")
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER")
    smtp_pass = os.environ.get("SMTP_PASS")
    to_addr = os.environ.get("DREAM_TO")
    from_addr = os.environ.get("DREAM_FROM", smtp_user)

    if not all([smtp_host, smtp_user, smtp_pass, to_addr]):
        out = journal_path.with_name(journal_path.stem + ".summary.txt")
        out.write_text(body, encoding="utf-8")
        print(f"smtp not configured — wrote summary to {out}", file=sys.stderr)
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(body)

    with smtplib.SMTP(smtp_host, smtp_port) as s:
        s.starttls()
        s.login(smtp_user, smtp_pass)
        s.send_message(msg)
    print(f"sent to {to_addr}", file=sys.stderr)


def parse_wake(s: str) -> datetime:
    """Resolve HH:MM to the next future occurrence."""
    hh, mm = (int(x) for x in s.split(":"))
    today = datetime.now().date()
    wake = datetime.combine(today, dtime(hh, mm))
    if wake <= datetime.now():
        wake += timedelta(days=1)
    return wake


def main() -> None:
    p = argparse.ArgumentParser(description="Dream overnight; summary at wake.")
    p.add_argument("--wake", default="07:00", help="wake time HH:MM (default 07:00)")
    p.add_argument(
        "--summarize-only",
        metavar="JOURNAL",
        help="skip dreaming, summarize an existing journal file and send",
    )
    args = p.parse_args()

    client = anthropic.Anthropic()

    if args.summarize_only:
        journal_path = Path(args.summarize_only)
    else:
        wake_at = parse_wake(args.wake)
        journal_path = JOURNAL_DIR / f"{wake_at.date().isoformat()}.txt"
        print(
            f"dreaming until {wake_at.isoformat()} · model={MODEL} · journal={journal_path}",
            file=sys.stderr,
        )
        dream_loop(client, journal_path, wake_at)

    print("waking; summarizing...", file=sys.stderr)
    summary = summarize(client, journal_path)
    send_summary(f"dream · {journal_path.stem}", summary, journal_path)


if __name__ == "__main__":
    main()
