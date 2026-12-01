import hashlib
import json
from typing import Any, Dict, List, Optional

from backend.rag.store import (
    MockKnowledgeStore,
    get_active_knowledge_store,
    knowledge_store,
)


class KnowledgePersistenceUnavailableError(RuntimeError):
    """Raised when durable persistent knowledge storage (ChromaDB) is unavailable."""


class KnowledgeService:
    """Service for managing tenant-scoped RAG knowledge base interactions."""

    def __init__(self, tenant_id: int, *, store: Any = None):
        self.tenant_id = int(tenant_id)
        self._store = store

    def _active_store(self) -> Any:
        if self._store is not None:
            return self._store
        return knowledge_store

    def require_real_store(self) -> Any:
        """Return the active persistent store or fail closed if only an in-memory mock exists."""
        store = self._store if self._store is not None else get_active_knowledge_store()
        if store is None or isinstance(store, MockKnowledgeStore):
            raise KnowledgePersistenceUnavailableError(
                "Persistent clinic knowledge store is unavailable."
            )
        return store

    def learn_info(
        self,
        text: str,
        category: str = "general",
        *,
        source: str = "manual",
        doc_id: Optional[str] = None,
        actor_user_id: Optional[int] = None,
        actor_username: Optional[str] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Add info to knowledge base."""
        metadata: Dict[str, Any] = {"category": category or "general"}
        if actor_user_id is not None:
            metadata["actor_user_id"] = int(actor_user_id)
        if isinstance(actor_username, str) and actor_username.strip():
            metadata["actor_username"] = actor_username.strip()
        if extra_metadata:
            for k, v in extra_metadata.items():
                if v is not None and k not in {"tenant_id", "source", "created_at"}:
                    metadata[k] = v
        return self._active_store().add(
            text=text,
            tenant_id=self.tenant_id,
            source=source,
            metadata=metadata,
            doc_id=doc_id,
        )

    def list_knowledge(self) -> List[Dict[str, Any]]:
        """List all knowledge for tenant."""
        return self._active_store().list_all(self.tenant_id)

    def get_item(self, item_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a single tenant-scoped knowledge entry by exact ID."""
        clean_id = str(item_id or "").strip()
        if not clean_id:
            return None
        store = self._active_store()
        item = store.get_by_id(clean_id, self.tenant_id)
        if not isinstance(item, dict):
            return None
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if meta.get("tenant_id") != self.tenant_id:
            return None
        return item

    def get_deletion_record(self, item_id: str) -> Optional[Dict[str, Any]]:
        """Fetch the latest durable deletion attribution record for a tenant-scoped item ID."""
        clean_id = str(item_id or "").strip()
        if not clean_id:
            return None
        store = self._active_store()
        if not hasattr(store, "get_deletion_record"):
            return None
        record = store.get_deletion_record(clean_id, self.tenant_id)
        if not isinstance(record, dict) or record.get("tenant_id") != self.tenant_id:
            return None
        return record

    def forget_info(
        self,
        item_id: str,
        *,
        execution_id: Optional[str] = None,
        action_id: Optional[str] = None,
        draft_version: Optional[int] = None,
        payload_digest: Optional[str] = None,
        snapshot_digest: Optional[str] = None,
        actor_user_id: Optional[int] = None,
    ) -> bool:
        """Delete info from knowledge base, recording durable attribution when supplied."""
        store = self._active_store()
        if execution_id is None:
            return store.delete(item_id, self.tenant_id)
        # A store exception can be raised after the physical deletion. Let the
        # executor reconcile the outcome without performing a second delete.
        return store.delete(
            item_id,
            self.tenant_id,
            execution_id=execution_id,
            action_id=action_id,
            draft_version=draft_version,
            payload_digest=payload_digest,
            snapshot_digest=snapshot_digest,
            actor_user_id=actor_user_id,
        )

    @staticmethod
    def compute_item_snapshot_digest(tenant_id: int, item: Dict[str, Any]) -> str:
        """Compute deterministic SHA-256 fingerprint of an exact resolved knowledge entry."""
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        raw_actor = meta.get("actor_user_id")
        actor_val: Optional[int] = None
        if raw_actor is not None and not isinstance(raw_actor, bool):
            try:
                actor_val = int(raw_actor)
            except (TypeError, ValueError):
                actor_val = None
        canonical = {
            "tenant_id": int(tenant_id),
            "id": str(item.get("id") or ""),
            "text": str(item.get("text") or ""),
            "source": str(meta.get("source") or ""),
            "created_at": str(meta.get("created_at") or ""),
            "category": str(meta.get("category") or "general"),
            "actor_user_id": actor_val,
        }
        encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
