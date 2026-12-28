"""Narrow routing correction. Existing financial and company scope rules remain."""
import re
from app.report_dialogue_v2 import question_plan as base_plan, conversation_message, company_key

def question_plan(question, history, package, company):
    q = " ".join(question.strip().casefold().rstrip("?! .").split())
    # Fix obvious spelling variants in intent, not the original stored question.
    normalized = re.sub(r"\bwhat dose\b", "what does", question, flags=re.I)
    normalized = re.sub(r"\bproducts?\b", "products", normalized, flags=re.I)
    plan = base_plan(normalized, history, package, company)
    if plan["action"] != "financial":
        # Direct retrieval for unambiguous topic follow-ups, not the old financial
        # rewrite or generic intent classifier. Respect explicit source restrictions.
        if plan["action"] == "original" and re.match(r"^(?:what about|how about|and)\b", q):
            if re.search(r"\b(?:capex|capacity|expansion|orders?|customers?|guidance|risks?|management|outlook|strategy|competition|business|products?)\b", q) and not re.search(r"\b(?:page|pages|web|browse|live)\b",q):
                return {"action":"topic", "question":question}
        return plan
    # Only inherit financial context for a metric, period or true reference.
    # A different named topic must never silently inherit the previous metric.
    m = re.match(r"^(?:what about|how about|and)\s+(.+)$", q)
    if m:
        tail=m[1]
        metric=re.search(r"\b(?:revenue|sales|ebitda|pat|profit|gross profit)\b",tail)
        temporal=re.fullmatch(r"(?:(?:the|in|for|previous|prior|last|same|this|current)\s+)*(?:[qh][1-4](?:\s*fy\s*(?:20)?\d{2})?|quarter|half.year|year|fy\s*(?:20)?\d{2})",tail)
        reference=re.fullmatch(r"(?:it|that|this|the (?:actual )?(?:amount|value|growth|margin))",tail)
        if not (metric or temporal or reference):
            return {"action":"topic","question":question}
    return plan
