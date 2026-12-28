"""Two-level, unverified document processing cache. Local trusted workspace only."""
from contextlib import closing, contextmanager
from pathlib import Path
import hashlib
import json
import sqlite3
from time import perf_counter

from app.ingestion.registry import DocumentRegistry
from app.ingestion.extraction import ExtractionService
from app.ingestion.pipeline import IngestionPipeline, package_fingerprint

APP_ID = 0x50434331
SCHEMA_VERSION = 1

class ProcessingCacheError(ValueError):
    pass

def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)

def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

class ProcessingCache:
    def __init__(self, path):
        self.path = Path(path)
        with self.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            app = conn.execute('PRAGMA application_id').fetchone()[0]
            version = conn.execute('PRAGMA user_version').fetchone()[0]
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if (app, version, tables) == (0, 0, set()):
                conn.execute('''CREATE TABLE artifacts (
                    cache_key TEXT PRIMARY KEY, descriptor TEXT NOT NULL,
                    payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL)''')
                conn.execute(f'PRAGMA application_id = {APP_ID}')
                conn.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
            elif (app, version, tables) != (APP_ID, SCHEMA_VERSION, {'artifacts'}):
                raise ProcessingCacheError('Incompatible cache database')

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as conn:
            with conn:
                yield conn

    def get(self, descriptor):
        identity = canonical(descriptor)
        with self.connection() as conn:
            row = conn.execute('SELECT descriptor,payload,payload_sha256 FROM artifacts WHERE cache_key=?',
                               (digest(identity),)).fetchone()
        if row is None:
            return None
        if row[0] != identity or digest(row[1]) != row[2]:
            raise ProcessingCacheError('Cached artifact integrity mismatch')
        return json.loads(row[1])

    def put(self, descriptor, value):
        identity, payload = canonical(descriptor), canonical(value)
        with self.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            key = digest(identity)
            row = conn.execute('SELECT descriptor,payload,payload_sha256 FROM artifacts WHERE cache_key=?',
                               (key,)).fetchone()
            if row is not None:
                if row != (identity, payload, digest(payload)):
                    raise ProcessingCacheError('Conflicting cached artifact')
                return False
            conn.execute('INSERT INTO artifacts VALUES (?,?,?,?)',
                         (key, identity, payload, digest(payload)))
        return True

    def count(self):
        with self.connection() as conn:
            return conn.execute('SELECT COUNT(*) FROM artifacts').fetchone()[0]

# A fallback must be retried rather than permanently cached.
NONCACHEABLE = {'structured_extraction_incomplete', 'structured_extraction_failed',
                'empty_extracted_text'}

def reusable(records):
    return (isinstance(records, list) and bool(records) and all(
        isinstance(r, dict) and isinstance(r.get('text'), str) and r['text'].strip()
        and r.get('source_fidelity_verified') is False
        and isinstance(r.get('review_flags'), list)
        and not NONCACHEABLE.intersection(r['review_flags']) for r in records))

class CachedExtractionService:
    def __init__(self, cache, extractor, namespace, parser_identity):
        self.cache, self.extractor = cache, extractor
        self.namespace, self.parser_identity = namespace, parser_identity
        self.hits = self.misses = 0

    def descriptor(self, document):
        return {'schema': SCHEMA_VERSION, 'stage': 'extraction',
                'namespace': self.namespace, 'parser': self.parser_identity,
                'document': document.to_dict()}

    def _check_records(self, records, document):
        if not isinstance(records, list) or not records:
            raise ProcessingCacheError('Invalid extraction inventory')
        expected = document.to_dict()
        pages = []
        for record in records:
            metadata = record['metadata']
            if any(metadata.get(k) != v for k, v in expected.items()):
                raise ProcessingCacheError('Extraction document identity mismatch')
            page = metadata.get('page')
            if type(page) is not int or page < 1:
                raise ProcessingCacheError('Invalid extraction page')
            pages.append(page)
        if sorted(pages) != list(range(1, len(records)+1)):
            raise ProcessingCacheError('Invalid extraction page inventory')

    def extract(self, path, document):
        # Check the actual input bytes even on a cache hit. Bounded read.
        with Path(path).open('rb') as stream:
            data = stream.read(document.size_bytes + 1)
        if len(data) != document.size_bytes or hashlib.sha256(data).hexdigest() != document.source_sha256:
            raise ProcessingCacheError('Source changed before extraction')
        identity = self.descriptor(document)
        records = self.cache.get(identity)
        if records is not None:
            if not reusable(records):
                raise ProcessingCacheError('Invalid cached extraction')
            self._check_records(records, document)
            self.hits += 1
            return records
        self.misses += 1
        records = self.extractor.extract(path, document)
        self._check_records(records, document)
        if reusable(records):
            self.cache.put(identity, records)
        return records

class CachedIngestionService:
    def __init__(self, cache, *, namespace, parser_identity, chunker_identity, extractor=None):
        if not isinstance(namespace, str) or not namespace.strip():
            raise ProcessingCacheError('Cache namespace required')
        if not all(isinstance(v, dict) and v for v in (parser_identity, chunker_identity)):
            raise ProcessingCacheError('Explicit processing versions required')
        self.cache = cache
        self.chunker_identity = json.loads(canonical(chunker_identity))
        self.extraction = CachedExtractionService(cache, extractor if extractor is not None else ExtractionService(),
                                                   namespace, json.loads(canonical(parser_identity)))
        self.pipeline = IngestionPipeline(extraction_service=self.extraction)
        self.registry = self.pipeline.registry
        self.events = []

    def descriptor(self, document, layout):
        return {'schema': SCHEMA_VERSION, 'stage': 'package',
                'extraction': self.extraction.descriptor(document),
                'chunker': self.chunker_identity, 'layout': layout}

    def _check_package(self, document, package):
        if (package.get('document') != document.to_dict()
                or package.get('source_mode') != 'fresh_extraction'
                or package.get('status') != 'staged_unverified'
                or package.get('activation_ready') is not False
                or package.get('source_fidelity_verified') is not False
                or package.get('package_sha256') != package_fingerprint(package)
                or package['financial_facts']['verified_financial_records']
                or not reusable(package['extraction_records'])):
            raise ProcessingCacheError('Invalid staged package cache entry')
        for fact in package['financial_facts']['candidates']:
            if (fact.get('financial_fact_authorized') is not False
                    or fact.get('source_fidelity_verified') is not False):
                raise ProcessingCacheError('Unauthorized cached financial candidate')
        for item in package['children'] + package['parents']:
            if (item['metadata']['activation_ready'] is not False
                    or item['metadata']['source_fidelity_verified'] is not False):
                raise ProcessingCacheError('Unauthorized cached evidence')

    def ingest(self, path, *, company, document_type, document_period_end=None,
               publication_date=None, transcript_layout=None):
        started = perf_counter()
        # Registration verifies document bytes and metadata on every request.
        metadata = dict(company=company, document_type=document_type,
                        document_period_end=document_period_end, publication_date=publication_date)
        document, created = self.registry.register(path, **metadata)
        identity = self.descriptor(document, transcript_layout)
        previous_hits, previous_misses = self.extraction.hits, self.extraction.misses
        package = self.cache.get(identity)
        hit = package is not None
        if hit:
            self._check_package(document, package)
        else:
            receipt = self.pipeline.ingest(path, **metadata, transcript_layout=transcript_layout)
            package = receipt['package']
            if package['document'] != document.to_dict():
                raise ProcessingCacheError('Document changed during processing')
            if reusable(package['extraction_records']):
                self._check_package(document, package)
                # Full deterministic replay before admitting into the cache.
                if self.pipeline.validate_package(document, package) is not True:
                    raise ProcessingCacheError('Package replay failed')
                self.cache.put(identity, package)
        self.events.append({'package_hit': hit,
                            'extraction_hits': self.extraction.hits - previous_hits,
                            'extraction_misses': self.extraction.misses - previous_misses,
                            'elapsed_ms': (perf_counter()-started)*1000})
        return {'registration_created': created, 'package': package}
