"""The company and type of an earnings call, read from its first page without a paid call (Release1_Upload_Fix)."""
import re


def local_title(pages, validate):
    first = " ".join(pages.get(1,"").split())
    second = " ".join(pages.get(2,"").split())
    hit = re.match(
        r'^(?:Page 1 of [0-9]+ )?[“"]?([A-Za-z0-9][A-Za-z0-9&.,() -]{0,120}? (?:Limited|Ltd\.?)) '
        r'Q[1-4] FY ?(?:20)?[0-9]{2}(?:-[0-9]{2})? Earnings Conference Call\b',
        first, re.I)
    if not hit or not re.search(r'\bModerator\s*:',first,re.I):
        return
    company = hit[1]
    if not second.casefold().startswith(company.casefold()+" "):
        return
    if re.search(r'\b(?:period|quarter|year) ended\b', " ".join(pages.values()),re.I):
        return
    candidate = {k:dict(value=v, page=1, quote=hit[0]) for k,v in
                 [('company',company),('document_type','earnings_transcript')]}
    metadata, missing = validate(candidate,pages)
    if metadata==dict(company=company,document_type='earnings_transcript') and missing==['document_period_end']:
        return dict(status='clarification_required', metadata=metadata,
                    missing_fields=missing, metadata_verified=False, llm_tokens=0)


def local_notice(pages):
    """A results filing or an order notice, known from the company's letter to the stock exchange. Free."""
    first, everything = " ".join(pages.get(1, "").split()), " ".join(" ".join(pages.values()).split())
    if not re.search(r"Listing Obligations", first) or re.search(r"\bModerator\s*:", everything):
        return None
    name = re.search(r"\b[Ff]or,? ((?:[A-Z][\w&.()'-]* ){1,7}?(?:LIMITED|Limited|LTD\.?|Ltd\.?))(?![A-Za-z])", first)
    if not name:
        return None
    if re.search(r"financial results", first, re.I) and re.search(r"board (?:meeting|of directors)", first, re.I) and re.search(r"revenue from operations", everything, re.I):
        kind = "quarterly_results"
    elif re.search(r"entity awarding the order|(?:receipt|award|received|bagged|secured)\b[^.]{0,60}\b(?:order|contract|letter of award)", everything, re.I) and not re.search(r"financial results|revenue from operations", everything, re.I):
        kind = "order_notice"
    else:
        return None
    company = name[1].title() if name[1].isupper() else name[1]
    return dict(status="clarification_required", metadata=dict(company=company, document_type=kind), missing_fields=["document_period_end"], metadata_verified=False, llm_tokens=0)


def bind_upload_title(application):
    from app import document_backend_v2 as backend, document_intake as intake
    existing = backend.classify_session_document

    def classify(app, pdf):
        if app is application:
            sample = intake.extract_metadata_sample(pdf)
            matched = local_title(sample, intake.validate_candidate) or local_notice(sample)
            if matched is not None:
                return matched
        return existing(app, pdf)
    classify._r1_upload = True
    backend.classify_session_document = classify
