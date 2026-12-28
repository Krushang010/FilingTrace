"""Small-talk additions; financial intent routing remains untouched."""
import re
from app.research_policy import conversation_message as original

def conversation_message(question):
    q=" ".join(question.casefold().split()).rstrip(".!?").strip()
    if q in {"hindi or english","hindi ya english","can you speak hindi","do you speak hindi","hindi mein baat karo","हिंदी या अंग्रेज़ी","हिंदी में बात करो"}:
        return "We can talk in English, Hindi or Hinglish. Aap jis language mein comfortable hain, usmein pooch sakte hain. Financial answers will stay grounded in your PDFs."
    if re.fullmatch(r"(?:aap )?(?:kaun|kon|koun) ho(?: aap)?",q) or q in {"आप कौन हैं","आप कौन हो"}:
        return "Main aapka financial research assistant hoon. Aap financial PDF upload karke results, management commentary aur financial data ke baare mein pooch sakte hain."
    if q in {"namaste","namaskar","नमस्ते","नमस्कार"}:
        return "Namaste! Main aapki kya madad kar sakta hoon?"
    return original(question)
