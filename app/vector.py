import logging
import time
from app.observability import trace
from functools import lru_cache
from pinecone import Pinecone, ServerlessSpec
from app.config import settings

log = logging.getLogger(__name__)

@lru_cache(maxsize=1)
def index():
    s = settings()
    if not s.pinecone_api_key:
        raise RuntimeError("Pinecone API key is not set. Please set the PINECONE_API_KEY environment variable.")
    if not s.pinecone_index_name:
        raise RuntimeError("Pinecone index name is not set. Please set the PINECONE_INDEX_NAME environment variable.")
    pinecone = Pinecone(api_key=s.pinecone_api_key)
    name = s.pinecone_index_name
    try:
        info = pinecone.describe_index(name)
    except Exception as e:
        if getattr(e, 'status', None) != 404:
            raise
        log.info('Creating Pinecone index %s (dimension: %d, metric: cosine)', name, s.embed_dim)
        try:
            pinecone.create_index(name=name, dimension=s.embed_dim, metric='cosine', spec=ServerlessSpec(cloud=s.pinecone_cloud, region=s.pinecone_region))
        except Exception as create_e:
            if getattr(create_e, 'status', None) != 409:
                raise

    info = pinecone.describe_index(name)
    if int(info.dimension) != s.embed_dim:
        raise ValueError(f'Pinecone index dimension mismatch: expected {s.embed_dim}, got {info.dimension} Use a different index name or create a new one with the correct dimension.')
    if str(info.metric) != 'cosine':
        raise ValueError(f'Pinecone index metric mismatch: expected cosine, got {info.metric}.')
    deadline = time.monotonic() + s.pinecone_read_timeout
    while not pinecone.describe_index(name).status['ready']:
        if time.monotonic() >= deadline:
            raise TimeoutError(f'Pinecone index {name} was not ready within {s.pinecone_read_timeout}s')
        time.sleep(3)
    log.info('Pinecone index %s ready', name)
    return pinecone.Index(name)


def namespace(tenant):
    return 'tenant-' + tenant

@trace("upsert")
def upsert(tenant, records):
    return index().upsert(vectors=records, namespace=namespace(tenant))

@trace("search")
def search(tenant, vector, groups, owner, limit=5):
    acl = {'$or': [{'allowed_groups': {'$in': list(groups)}}, {'owner_sub': {'$eq': owner}}]}
    result = index().query(vector=vector, top_k=limit, include_metadata=True, namespace=namespace(tenant), filter=acl)
    return [{'id': m.id, 'score': m.score, 'metadata': m.metadata or {}} for m in result.matches]

def delete_document(tenant, ids):
    if ids:
        index().delete(ids=ids, namespace=namespace(tenant))
