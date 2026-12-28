"""System V2 deterministic preflight and validated LLM routing."""

from copy import deepcopy
from time import perf_counter

import re
import pandas as pd

from app.retrieval.service import build_source_scope

FROZEN_COMPANY_ALIASES = {'Sudeep Pharma Limited': ('Sudeep Pharma',), 'Macpower CNC Machines Limited': ('Macpower',)}

def execute_clarification_118b(state):

    return {
        "clarification": state["plan"]["clarification"],
        "evidence_status": "not_applicable",
        "status": "needs_clarification",
        "path": state["path"] + ["execute_clarification"]
    }

def fiscal_quarter_end_173(quarter, fiscal_year):

    fiscal_year = int(fiscal_year)

    if fiscal_year < 100:
        fiscal_year += 2000

    # Indian April–March financial year convention

    dates = {
        1: (fiscal_year - 1, 6, 30),
        2: (fiscal_year - 1, 9, 30),
        3: (fiscal_year - 1, 12, 31),
        4: (fiscal_year, 3, 31)
    }

    year, month, day = dates[int(quarter)]

    return pd.Timestamp(
        year=year, month=month, day=day
    )

class RoutingService:

    def __init__(
        self,
        knowledge_base,
        gateway,
        prompt_registry
    ):

        self._gateway = gateway
        self._prompts = prompt_registry

        self._companies = tuple(sorted({
            chunk["metadata"]["company"]
            for chunk in knowledge_base.corpus
            if chunk["metadata"].get("company")
        }))

        self._company_aliases = deepcopy(
            FROZEN_COMPANY_ALIASES
        )

        # Preserve the evaluated V2 capabilities.
        # Generalized capabilities will come later.

        self._capabilities = {
            "company": knowledge_base.retrieval_config[
                "routing"
            ]["structured_company"],

            "metrics": [
                "revenue", "ebitda", "pat", "eps"
            ],

            "periods": [
                "Q2FY27", "Q2FY26",
                "H1FY27", "H1FY26"
            ],

            "accounting_basis": "consolidated",

            "operations": [
                "lookup", "growth", "margin"
            ]
        }

    def generate_plans(self, questions):

        plans, tokens = self._gateway.route_json(
            self._prompts.get("router_prompt"),
            questions
        )

        # Explicit validation remains active even
        # when Python runs in optimized mode.

        if set(plans) != set(questions):

            raise ValueError(
                "Routing response request IDs mismatch"
            )

        return plans, tokens

    @staticmethod
    def execute_clarification(state):

        return execute_clarification_118b(state)

    def diagnostics(self):

        return {
            "companies": list(self._companies),

            "structured_capabilities":
                deepcopy(self._capabilities),

            "supported_routes": [
                "structured", "hybrid", "clarify"
            ],

            "request_scoped_gateway": True,

            "deterministic_preflight": True,

            "global_execution_replacement": False
        }

    def mentioned_companies(self, question):
        return [company for company, aliases in self._company_aliases.items() if any((re.search('\\b' + re.escape(alias) + '\\b', question, re.IGNORECASE) for alias in aliases))]

    def preflight(self, question, company, as_of=None):
        if not isinstance(question, str) or not question.strip():
            raise ValueError('Question cannot be empty')
        if company not in self._companies:
            raise ValueError(f'Unsupported company: {company}')
        if as_of is None:
            as_of = pd.Timestamp.today().normalize()
        q = question.lower()
        mentioned = self.mentioned_companies(question)
        comparative = bool(re.search('\\b(compare|comparison|versus|vs|relative to)\\b', q))
        if len(mentioned) == 1 and mentioned[0] != company and (not comparative):
            return {'action': 'clarify', 'code': 'company_conflict', 'message': f'You selected {company}, but your question refers to {mentioned[0]}. Which company would you like to analyze?'}
        actual_intent = bool(re.search('\\b(actual|reported|realized|realised)\\b', q))
        forward_intent = bool(re.search('\\b(forecast|guidance|target|projected|projection|expected|estimate|outlook|prediction)\\b', q))
        periods = re.findall('\\bQ([1-4])\\s*FY\\s*(\\d{4}|\\d{2})\\b', question, re.IGNORECASE)
        if actual_intent and (not forward_intent) and (len(periods) == 1):
            quarter, year = periods[0]
            period_end = fiscal_quarter_end_173(quarter, year)
            if period_end > as_of:
                return {'action': 'abstain', 'code': 'future_actual_period', 'message': f'Q{quarter} FY{year} ends on {period_end.date()}. Actual results for this unfinished period are not available. Would you like historical results or guidance?'}
        presentation_only = bool(re.search('\\b(solely|only|exclusively)\\b[^.!?]{0,100}\\b(investor presentation|presentation)\\b', q))
        call_reference = bool(re.search('\\b(earnings[- ]call|conference[- ]call|q&a)\\b', q))
        correction_intent = bool(re.search('\\b(correct\\w*|clarif\\w*|revis\\w*)\\b', q))
        if presentation_only and call_reference and correction_intent:
            return {'action': 'clarify', 'code': 'source_intent_conflict', 'message': 'Your question asks about an earnings-call correction but restricts evidence to the investor presentation. May I use the earnings-call transcript, or should I retain the presentation-only restriction?'}
        return {'action': 'continue', 'code': None, 'message': None}

    def validate_plan(self, state):
        plan = state['plan']
        route = plan.get('route')
        reason = 'Route accepted'
        if not route in {'structured', 'hybrid', 'clarify'}:
            raise ValueError('Invalid routing plan')
        if route == 'structured':
            periods = plan.get('periods') or []
            operation = plan.get('operation')
            basis = plan.get('accounting_basis')
            supported = state['company'] == self._capabilities['company'] and plan.get('metric') in self._capabilities['metrics'] and (operation in self._capabilities['operations']) and bool(periods) and all((p in self._capabilities['periods'] for p in periods)) and (basis in {None, 'consolidated'}) and (operation != 'growth' or len(periods) == 2) and (operation != 'lookup' or len(periods) == 1) and (operation != 'margin' or (len(periods) == 1 and plan.get('metric') in {'ebitda', 'pat'}))
            if not supported:
                route = 'hybrid'
                reason = 'Structured capability mismatch; fallback to hybrid retrieval'
        if route == 'clarify':
            if not plan.get('clarification'):
                raise ValueError('Clarification route requires a question')
        return {'effective_route': route, 'validation_reason': reason, 'path': state['path'] + ['validate_plan']}

    def preflight_ask(self, question, company, fallback):
        started = perf_counter()
        decision = self.preflight(question, company)
        if decision['action'] == 'continue':
            mentioned = self.mentioned_companies(question)
            comparative = bool(re.search('\\b(compare|comparison|versus|vs|relative to)\\b', question, re.IGNORECASE))
            if len(mentioned) > 1 and comparative:
                decision = {'action': 'clarify', 'code': 'multi_company_not_supported', 'message': 'The current system supports one company per request. Please select one company for analysis.'}
        if decision['action'] == 'continue':
            return fallback(question, company)
        scope = build_source_scope(question, company)
        scope['document_types'] = sorted(scope['document_types'])
        action = 'clarification_response' if decision['action'] == 'clarify' else 'preflight_abstention'
        return {'question': question, 'company': company, 'route': 'clarify' if decision['action'] == 'clarify' else 'abstain', 'plan': None, 'validation_reason': decision['message'], 'source_scope': scope, 'request_status': 'completed', 'answer': None, 'candidate_answer': None, 'clarification': decision['message'] if decision['action'] == 'clarify' else None, 'message': decision['message'], 'preflight_code': decision['code'], 'evidence': [], 'provenance': [], 'verification_status': 'not_applicable', 'errors': [], 'final_action': action, 'trace': ['preflight_validation', action], 'recovery_rounds': 0, 'revision_rounds': 0, 'routing_tokens': 0, 'llm_tokens': 0, 'embedding_tokens': 0, 'elapsed_seconds': perf_counter() - started, 'runtime_state': None}
