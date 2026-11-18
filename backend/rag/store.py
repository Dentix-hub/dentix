import json
import logging
logger = logging.getLogger(__name__)
import os
import uuid
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone
PERSIST_DIRECTORY = os.path.join(os.path.dirname(os.path.dirname(os.path.
    dirname(__file__))), 'rag_storage')
try:
    import chromadb
    from chromadb.utils import embedding_functions
    RAG_AVAILABLE = True
except Exception:
    RAG_AVAILABLE = False
    logger.info(
        'RAG dependencies (chromadb) not available. RAG features disabled.'
        )


class KnowledgeStoreInterface:
    """Interface for KnowledgeStore to ensure consistency between Real and Mock implementations."""

    def add(self, text: str, tenant_id: int, source: str='manual', metadata:
        Optional[Dict[str, Any]]=None, doc_id: Optional[str]=None) ->str:
        pass

    def search(self, query: str, tenant_id: int, n_results: int=2) ->List[Dict
        [str, Any]]:
        pass

    def list_all(self, tenant_id: int) ->List[Dict[str, Any]]:
        pass

    def get_by_id(self, doc_id: str, tenant_id: int) ->Optional[Dict[str, Any]]:
        pass

    def get_deletion_record(self, doc_id: str, tenant_id: int) ->Optional[Dict[str, Any]]:
        pass

    def delete(
        self,
        doc_id: str,
        tenant_id: int,
        *,
        execution_id: Optional[str]=None,
        action_id: Optional[str]=None,
        draft_version: Optional[int]=None,
        payload_digest: Optional[str]=None,
        snapshot_digest: Optional[str]=None,
        actor_user_id: Optional[int]=None,
    ) ->bool:
        pass


class RealKnowledgeStore(KnowledgeStoreInterface):
    """
    Manages local vector database (ChromaDB) for RAG.
    Handles storage, retrieval, and management of clinic knowledge.
    """

    def __init__(self, *, persist_directory: Optional[str]=None, embedding_fn: Optional[Any]=None):
        target_dir = persist_directory or PERSIST_DIRECTORY
        if not os.path.exists(target_dir):
            os.makedirs(target_dir, exist_ok=True)
        self.persist_directory = target_dir
        self.client = chromadb.PersistentClient(path=target_dir)
        self.embedding_fn = (
            embedding_fn
            if embedding_fn is not None
            else embedding_functions.SentenceTransformerEmbeddingFunction(
                model_name='all-MiniLM-L6-v2'
            )
        )
        self.collection = self.client.get_or_create_collection(name=
            'clinic_knowledge', embedding_function=self.embedding_fn)

    def add(self, text: str, tenant_id: int, source: str='manual', metadata:
        Optional[Dict[str, Any]]=None, doc_id: Optional[str]=None) ->str:
        if doc_id is not None:
            clean_id = str(doc_id).strip()
            if not clean_id:
                raise ValueError('doc_id must be non-empty when provided.')
            resolved_doc_id = clean_id
        else:
            resolved_doc_id = str(uuid.uuid4())
        meta = {k: v for k, v in dict(metadata or {}).items() if v is not None}
        # Tenant identity is a trusted application boundary. Caller-provided
        # metadata must never be able to move a document between tenants.
        meta.update({'tenant_id': tenant_id, 'source': source, 'created_at':
            datetime.now(timezone.utc).isoformat()})
        self.collection.add(documents=[text], metadatas=[meta], ids=[resolved_doc_id])
        return resolved_doc_id

    def search(self, query: str, tenant_id: int, n_results: int=2) ->List[Dict
        [str, Any]]:
        results = self.collection.query(query_texts=[query], n_results=
            n_results, where={'tenant_id': tenant_id})
        formatted_results = []
        if results['documents']:
            for i, doc in enumerate(results['documents'][0]):
                formatted_results.append({'id': results['ids'][0][i],
                    'text': doc, 'metadata': results['metadatas'][0][i],
                    'distance': results['distances'][0][i] if results[
                    'distances'] else 0})
        return formatted_results

    def list_all(self, tenant_id: int) ->List[Dict[str, Any]]:
        results = self.collection.get(where={'tenant_id': tenant_id})
        formatted_results = []
        if results['documents']:
            for i, doc in enumerate(results['documents']):
                formatted_results.append({'id': results['ids'][i], 'text':
                    doc, 'metadata': results['metadatas'][i]})
        return formatted_results

    def get_by_id(self, doc_id: str, tenant_id: int) ->Optional[Dict[str, Any]]:
        if not doc_id or not isinstance(doc_id, str):
            return None
        results = self.collection.get(ids=[doc_id], where={'tenant_id': tenant_id})
        ids = results.get('ids') or []
        if not ids:
            return None
        docs = results.get('documents') or []
        metas = results.get('metadatas') or []
        meta = metas[0] if metas else {}
        if not isinstance(meta, dict) or meta.get('tenant_id') != tenant_id:
            return None
        return {
            'id': ids[0],
            'text': docs[0] if docs else '',
            'metadata': meta,
        }

    def _deletion_journal_path(self) -> str:
        return os.path.join(self.persist_directory, "dentix_knowledge_deletions.jsonl")

    def get_deletion_record(self, doc_id: str, tenant_id: int) ->Optional[Dict[str, Any]]:
        if not doc_id or not isinstance(doc_id, str):
            return None
        clean_id = doc_id.strip()
        jpath = self._deletion_journal_path()
        if not os.path.exists(jpath):
            return None
        latest: Optional[Dict[str, Any]] = None
        with open(jpath, "r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    entry = json.loads(raw)
                except Exception:
                    continue
                if (
                    isinstance(entry, dict)
                    and entry.get("doc_id") == clean_id
                    and entry.get("tenant_id") == int(tenant_id)
                ):
                    latest = entry
        return latest

    def delete(
        self,
        doc_id: str,
        tenant_id: int,
        *,
        execution_id: Optional[str]=None,
        action_id: Optional[str]=None,
        draft_version: Optional[int]=None,
        payload_digest: Optional[str]=None,
        snapshot_digest: Optional[str]=None,
        actor_user_id: Optional[int]=None,
    ) ->bool:
        tenant_filter = {"tenant_id": tenant_id}
        existing = self.collection.get(ids=[doc_id], where=tenant_filter)
        if not existing['ids']:
            return False
        self.collection.delete(ids=[doc_id], where=tenant_filter)
        record = {
            "event": "deleted",
            "doc_id": str(doc_id).strip(),
            "tenant_id": int(tenant_id),
            "execution_id": str(execution_id) if execution_id else None,
            "action_id": str(action_id) if action_id else None,
            "draft_version": int(draft_version) if draft_version is not None else None,
            "payload_digest": str(payload_digest) if payload_digest else None,
            "snapshot_digest": str(snapshot_digest) if snapshot_digest else None,
            "actor_user_id": int(actor_user_id) if actor_user_id is not None else None,
            "deleted_at": datetime.now(timezone.utc).isoformat(),
        }
        jpath = self._deletion_journal_path()
        with open(jpath, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return True


class MockKnowledgeStore(KnowledgeStoreInterface):
    """Fallback store when RAG dependencies are missing."""

    def __init__(self):
        self._store: Dict[str, Dict[str, Any]] = {}

    def add(self, text: str, tenant_id: int, source: str='manual', metadata:
        Optional[Dict[str, Any]]=None, doc_id: Optional[str]=None) ->str:
        resolved_doc_id = str(doc_id).strip() if doc_id is not None else f'mock-{uuid.uuid4().hex[:8]}'
        meta = {k: v for k, v in dict(metadata or {}).items() if v is not None}
        meta.update({'tenant_id': tenant_id, 'source': source, 'created_at': datetime.now(timezone.utc).isoformat()})
        self._store[resolved_doc_id] = {
            'text': text, 'tenant_id': tenant_id,
            'metadata': meta, 'source': source,
        }
        return resolved_doc_id

    def search(self, query: str, tenant_id: int, n_results: int=2) ->List[Dict
        [str, Any]]:
        return [
            {'id': k, 'text': v['text'], 'metadata': v['metadata'], 'distance': 0}
            for k, v in self._store.items() if v['tenant_id'] == tenant_id
        ][:n_results]

    def list_all(self, tenant_id: int) ->List[Dict[str, Any]]:
        return [
            {'id': k, 'text': v['text'], 'metadata': v['metadata']}
            for k, v in self._store.items() if v['tenant_id'] == tenant_id
        ]

    def get_by_id(self, doc_id: str, tenant_id: int) ->Optional[Dict[str, Any]]:
        item = self._store.get(doc_id)
        if item is None or item.get('tenant_id') != tenant_id:
            return None
        return {'id': doc_id, 'text': item['text'], 'metadata': item['metadata']}

    def get_deletion_record(self, doc_id: str, tenant_id: int) ->Optional[Dict[str, Any]]:
        return None

    def delete(
        self,
        doc_id: str,
        tenant_id: int,
        *,
        execution_id: Optional[str]=None,
        action_id: Optional[str]=None,
        draft_version: Optional[int]=None,
        payload_digest: Optional[str]=None,
        snapshot_digest: Optional[str]=None,
        actor_user_id: Optional[int]=None,
    ) ->bool:
        _ = (execution_id, action_id, draft_version, payload_digest, snapshot_digest, actor_user_id)
        if doc_id in self._store and self._store[doc_id]['tenant_id'] == tenant_id:
            del self._store[doc_id]
            return True
        return False


_knowledge_store_instance = None


def _get_store_instance():
    """Lazy initialization for knowledge store."""
    global _knowledge_store_instance
    if _knowledge_store_instance is None:
        import sys
        is_testing = "pytest" in sys.modules or os.getenv("TESTING") == "True" or os.getenv("ENVIRONMENT") == "testing"
        if RAG_AVAILABLE and not is_testing:
            _knowledge_store_instance = RealKnowledgeStore()
        else:
            _knowledge_store_instance = MockKnowledgeStore()
    return _knowledge_store_instance



def get_active_knowledge_store():
    """Return the underlying initialized knowledge store instance."""
    return _get_store_instance()


class _KnowledgeStoreProxy:
    """Proxy that lazily initializes the real store on first use."""

    def __getattr__(self, name):
        return getattr(_get_store_instance(), name)


knowledge_store = _KnowledgeStoreProxy()
