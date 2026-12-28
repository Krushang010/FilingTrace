"""Request-scoped System V2 LangGraph workflow."""

from copy import deepcopy
from typing import TypedDict

from langgraph.graph import StateGraph, START, END

from app.retrieval.service import EvidenceIntegrityError
from app.orchestration.nodes import live_decision

class AgentState(TypedDict, total=False):
    qid: str
    route: str
    coverage: list
    result: dict
    recovery_rounds: int
    revision_rounds: int
    recovery_allowed: bool
    recovery_success: bool
    trace: list
    final_action: str
    output: dict

class ScopedHybridState(AgentState, total=False):
    question: str
    company: str
    scope: dict
    initial_ids: list
    requirements: list
    evidence: list
    coverage_details: list
    search_queries: list
    llm_tokens: int
    embedding_tokens: int

class HybridWorkflow:

    EXECUTION_NODES = (
        "assess_coverage",
        "recover_evidence",
        "generate_answer",
        "regenerate_answer",
        "correct_claims"
    )

    TERMINAL_ACTIONS = (
        "return_answer",
        "return_partial_answer",
        "stop_review_required"
    )

    IMMUTABLE_FIELDS = (
        "question",
        "company",
        "scope",
        "route",
        "initial_ids"
    )

    RECURSION_LIMIT = 20

    def __init__(self, node_service):

        self._nodes = node_service
        self._state_fields = frozenset(
            ScopedHybridState.__annotations__
        )

        callbacks = node_service.nodes()

        if set(callbacks) != set(self.EXECUTION_NODES):
            raise ValueError("Unexpected graph execution nodes")

        # Explicit map of all reachable hybrid actions.
        # Structured and clarification routes are handled
        # outside this graph.

        self._routing = {
            name: name for name in self.EXECUTION_NODES
        }

        self._routing.update({
            name: "finish"
            for name in self.TERMINAL_ACTIONS
        })

        builder = StateGraph(ScopedHybridState)

        for name, callback in callbacks.items():

            builder.add_node(
                name,
                self._checked_callback(callback)
            )

        builder.add_node(
            "finish",
            self._checked_callback(
                node_service.guard(self._finish)
            )
        )

        # Preserve the original V2 conditional topology.

        builder.add_conditional_edges(
            START,
            self._decide,
            self._routing
        )

        for name in self.EXECUTION_NODES:

            builder.add_conditional_edges(
                name,
                self._decide,
                self._routing
            )

        builder.add_edge("finish", END)

        self._graph = builder.compile()

    def _checked_callback(self, callback):

        def execute(state):

            update = callback(state)

            if not isinstance(update, dict):

                raise EvidenceIntegrityError(
                    "Invalid graph node update"
                )

            unexpected = set(update) - self._state_fields

            if unexpected:

                raise EvidenceIntegrityError(
                    "Unrecognized graph state update"
                )

            return update

        return execute

    def _decide(self, state):

        # FN047: selected V2 decision policy.

        action = self._nodes.decide(state)

        if action not in self._routing:

            raise EvidenceIntegrityError(
                "Unexpected hybrid workflow action"
            )

        return action

    def _finish(self, state):

        selected_action = self._decide(state)

        if selected_action not in self.TERMINAL_ACTIONS:

            raise EvidenceIntegrityError(
                "Nonterminal state reached finish"
            )

        # FN062 originally used FN053.
        # Preserve its terminal behavior and explicitly
        # compare it with the selected V2 policy.

        original_action = live_decision(state)

        if original_action != selected_action:

            raise EvidenceIntegrityError(
                "Inconsistent final release decision"
            )

        return {
            "final_action": selected_action,
            "output": deepcopy(state.get("result")),
            "trace": state["trace"] + [selected_action]
        }

    def invoke(self, state):

        if not isinstance(state, dict):
            raise ValueError("Invalid graph input")

        if state.get("route") != "hybrid":
            raise ValueError("Hybrid workflow requires hybrid route")

        unexpected = set(state) - self._state_fields

        if unexpected:
            raise ValueError("Unrecognized graph input fields")

        self._nodes.validate_state(state)

        snapshot = {
            key: deepcopy(state[key])
            for key in self.IMMUTABLE_FIELDS
        }

        final = self._graph.invoke(
            deepcopy(state),
            config={
                "recursion_limit": self.RECURSION_LIMIT
            }
        )

        self._nodes.validate_state(final)

        for key, value in snapshot.items():

            if final[key] != value:

                raise EvidenceIntegrityError(
                    "Graph changed immutable request boundaries"
                )

        expected_action = self._decide(final)

        if (
            expected_action not in self.TERMINAL_ACTIONS
            or final.get("final_action") != expected_action
        ):

            raise EvidenceIntegrityError(
                "Graph terminated inconsistently"
            )

        if final.get("output") != final.get("result"):

            raise EvidenceIntegrityError(
                "Final output differs from candidate result"
            )

        return final

    def diagnostics(self):

        return {
            "state_fields": len(self._state_fields),
            "execution_nodes": len(self.EXECUTION_NODES),
            "finish_nodes": 1,
            "routing_actions": len(self._routing),
            "recursion_limit": self.RECURSION_LIMIT,
            "global_graph_replacement": False,
            "request_scoped_callbacks": True
        }
