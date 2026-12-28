"""What every request shares: models, prompts, and an empty knowledge base. The knowledge comes from the PDFs in the chat.

In:  the project folder
Out: resources that build a gateway and a verifier for one request
"""
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.generation.gateway import ModelGateway
from app.settings import PROMPTS, SETTINGS
from app.verification.service import VerificationService


class ApplicationResources:

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.settings, self.prompts = SETTINGS, PROMPTS
        self.knowledge_base = SimpleNamespace(corpus=[], vectors=np.empty((0, SETTINGS.embedding_dimensions), dtype=np.float32), index_by_id={},
                                              financial_registry={}, financial_records=[], trusted_chunk_hashes={})

    def page_registry(self):
        return []

    def create_request(self, provider):
        """Provider creation remains the caller's responsibility. No credentials are loaded here."""
        gateway = ModelGateway(provider, self.settings)
        return SimpleNamespace(gateway=gateway, verifier=VerificationService(gateway, self.prompts, self.knowledge_base.trusted_chunk_hashes))
