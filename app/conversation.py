"""What the agent says on a call. A fixed script: the opening, then only the approved questions.

There is no AI here on purpose. The user approved exact questions, so exactly those are asked.
"""
from app import db
from app.text import mask_phones

GOODBYE = "Thank you, that is all. Goodbye."


def opening(count: int) -> str:
    return ("Hello. I am an AI assistant, not a person. I am calling for a home buyer and this call is written down. "
            f"I have {count} short question{'s' if count != 1 else ''}. ")


def advance(job_id: int, heard: str | None = None) -> tuple[str, bool]:
    """Save what the broker said and return (what to say next, whether the call is over)."""
    with db.tx() as conn:
        job = conn.execute("SELECT * FROM call_jobs WHERE id = %s FOR UPDATE", (job_id,)).fetchone()
        if not job or job["state"] != "calling" or not job["approved_at"]:
            return GOODBYE, True
        asked = conn.execute("SELECT coalesce(max(question_no), 0) AS n FROM call_turns WHERE job_id = %s AND speaker = 'agent'",
                             (job_id,)).fetchone()["n"]
        if heard is not None and asked:
            conn.execute("INSERT INTO call_turns (job_id, speaker, question_no, text) VALUES (%s, 'broker', %s, %s)",
                         (job_id, asked, mask_phones(heard)[:1000]))
        elif asked:                               # we reconnected in the middle: repeat the open question
            return job["questions"][asked - 1]["text"], False
        if asked >= len(job["questions"]):
            text, number = GOODBYE, None
        else:
            number = asked + 1
            text = (opening(len(job["questions"])) if asked == 0 else "") + job["questions"][number - 1]["text"]
        conn.execute("INSERT INTO call_turns (job_id, speaker, question_no, text) VALUES (%s, 'agent', %s, %s)",
                     (job_id, number, text))
    return text, number is None
