
"""Deterministic conversation without research access."""


def conversation_message(question):

    q = " ".join(question.casefold().split()).rstrip(".!?").strip()

    if q in {
        "hello", "hi", "hey",
        "good morning", "good afternoon", "good evening"
    }:
        return "Hello! How can I help you?"

    if q in {"thanks", "thank you"}:
        return "You're welcome!"

    if q in {
        "who are you",
        "what are you",
        "what can you do",
        "how can you help me",
        "what are your capabilities"
    }:
        return (
            "I am your financial research assistant. "
            "Upload financial PDFs and I can summarize them "
            "and answer evidence-grounded questions. "
            "Live market data and web search are not available."
        )

    return None
