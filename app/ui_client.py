
"""Local backend client and independent browser-session state."""

from decimal import Decimal, InvalidOperation
from math import isfinite
import re
import httpx


class UIError(Exception):

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class BackendClient:

    def __init__(self, port=8000, transport=None):

        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid local backend port")

        self.url = f"http://127.0.0.1:{port}"
        self.transport = transport

    def request(self, method, path, *, session_id=None, **kwargs):

        headers = dict(kwargs.pop("headers", {}))

        if session_id:
            headers["X-Session-ID"] = session_id

        try:
            with httpx.Client(
                base_url=self.url,
                trust_env=False,
                timeout=httpx.Timeout(180, connect=3),
                transport=self.transport
            ) as client:

                response = client.request(
                    method, path, headers=headers, **kwargs
                )

        except httpx.RequestError:
            raise UIError(
                "Backend unavailable or timed out. No automatic retry."
            ) from None

        if not response.is_success:

            messages = {
                400: "Invalid request.",
                404: "Session expired. Start a new chat.",
                409: "Session busy.",
                413: "File or request too large.",
                415: "PDF required.",
                422: "Check the request or document metadata.",
                429: "Request or session limit reached."
            }

            raise UIError(
                messages.get(
                    response.status_code,
                    "Backend could not complete the request."
                ),
                response.status_code
            )

        try:
            result = response.json()
        except ValueError:
            raise UIError("Invalid backend response.") from None

        if not isinstance(result, dict):
            raise UIError("Invalid backend response.")

        return result


class Workspace:

    def __init__(self, client):
        self.client = client
        self.session_id = None
        self.history = []
        self.uploads = []

    def ensure_session(self):

        if self.session_id is None:

            key = self.client.request(
                "POST", "/sessions"
            ).get("session_id")

            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}", key)
            ):
                raise UIError("Invalid session response.")

            self.session_id = key

    def new_chat(self):

        if self.session_id:
            try:
                self.client.request(
                    "DELETE",
                    "/sessions/current",
                    session_id=self.session_id
                )

            except UIError as error:

                if error.status != 404:
                    raise

        self.session_id = None
        self.history.clear()
        self.uploads.clear()

    def ask(self, question, company=None):

        if (
            not isinstance(question, str)
            or not question.strip()
            or len(question) > 4000
        ):
            raise UIError("Enter a question of up to 4000 characters.")

        self.ensure_session()

        result = self.client.request(
            "POST",
            "/ask",
            session_id=self.session_id,
            json={
                "question": question.strip(),
                "company": company or None
            }
        )

        self.history.append((question, result))
        self.history = self.history[-40:]

        return result

    def upload(self, filename, data, metadata):

        if (
            not isinstance(data, bytes)
            or not 0 < len(data) <= 50 * 1024**2
        ):
            raise UIError("Select a nonempty PDF of up to 50 MiB.")

        self.ensure_session()

        result = self.client.request(
            "POST",
            "/documents/upload",
            session_id=self.session_id,
            params={
                "filename": filename,
                **{k: v for k, v in metadata.items() if v}
            },
            headers={"Content-Type": "application/pdf"},
            content=data
        )

        if (
            result.get("status") != "staged_unverified"
            or result.get("activation_ready") is not False
            or result.get("indexed_for_research") is not False
        ):
            raise UIError("Unexpected document staging response.")

        if not any(
            r["package_sha256"] == result["package_sha256"]
            for r in self.uploads
        ):
            self.uploads.append(result)

        return result


def released_records(response):
    """Financial rows from cited deterministic provenance only."""

    if (
        response.get("final_action") not in {
            "return_answer", "return_partial_answer"
        }
        or response.get("verification_status")
            != "deterministic_checks_passed"
        or not isinstance(response.get("answer"), dict)
    ):
        return []

    cited = {
        eid
        for claim in response["answer"].get("claims", [])
        for eid in claim.get("citations", [])
    }

    chunks = {
        c.get("chunk_id")
        for c in response.get("evidence", [])
        if c.get("evidence_id") in cited
    }

    rows = []

    for record in response.get("provenance", []):

        keys = (
            "company", "metric", "period",
            "value", "unit", "accounting_basis"
        )

        if (
            record.get("chunk_id") not in chunks
            or any(record.get(k) is None for k in keys)
        ):
            continue

        try:
            number = Decimal(str(record["value"]))

            if not number.is_finite():
                continue

        except (InvalidOperation, ValueError):
            continue

        row = {k: str(record[k]) for k in keys}

        if row not in rows:
            rows.append(row)

    return rows


def comparable_chart(rows):

    if len(rows) < 2:
        return []

    dimensions = {
        (r["company"], r["metric"], r["unit"], r["accounting_basis"])
        for r in rows
    }

    periods = [r["period"] for r in rows]

    if not all(
        re.fullmatch(r"(?:Q[1-4]|H[12])?FY\d{2,4}", p)
        for p in periods
    ):
        return []

    kinds = {
        re.sub(r"FY\d{2,4}$", "", p)[:1]
        for p in periods
    }

    if (
        len(dimensions) != 1
        or len(kinds) != 1
        or len(set(periods)) != len(periods)
    ):
        return []

    values = [
        {
            "Period": r["period"],
            "Value": float(Decimal(r["value"]))
        }
        for r in rows
    ]

    return values if all(
        isfinite(r["Value"]) for r in values
    ) else []


def public_comparison_details(value):

    hidden = {
        "candidate_answer", "runtime_state",
        "execution_telemetry", "model_events",
        "api_attempts", "errors", "evidence",
        "text", "provenance"
    }

    if isinstance(value, dict):
        return {
            k: public_comparison_details(v)
            for k, v in value.items()
            if k not in hidden
        }

    if isinstance(value, list):
        return [public_comparison_details(v) for v in value]

    return value
