import logging
from pathlib import Path, PurePosixPath, PureWindowsPath

from src.config import settings
from src.db.enums.document_type import DocumentType
from src.db.enums.knowledge_types import KnowledgeType
from src.knowledge.corpus.builder import CorpusBuilder
from src.knowledge.documents_schema.corpus_build_result import CorpusBuilderResult
from src.rag.rag_schemas.search_filter import SearchFilter
from src.rag.retrieval.agentic.models import AgenticContext
from src.rag.retrieval.retrieval import Retrieval
from src.rag.storage.base_vector_store import VectorSearchResult
from src.repositories.config_bundle_repo import ConfigBundleRepository
from src.repositories.document_repo import DocumentRepository
from src.repositories.knowledge_domain_repo import KnowledgeDomainRepository
from src.repositories.tag_repo import TagRepository

logger = logging.getLogger(__name__)

_FORBIDDEN_PREFIXES = ("/etc/", "/proc/", "/sys/", "/root/", "/var/run/", "c:/windows", "c:\\windows")
_FORBIDDEN_FILENAMES = {".env", ".env.local", ".env.production", "passwd", "shadow", "id_rsa"}


def validate_safe_ingest_path(source: str, allowed_dir: str | None = None) -> str:
    """Prevent path traversal and reading sensitive system/config files during file ingestion."""
    if not source or not source.strip() or "\x00" in source:
        raise ValueError("Invalid file source path")

    cleaned = source.strip()
    posix_parts = PurePosixPath(cleaned).parts
    win_parts = PureWindowsPath(cleaned).parts
    if ".." in posix_parts or ".." in win_parts:
        raise ValueError(f"Path traversal ('..') is not allowed in source path: {source}")

    lower_cleaned = cleaned.lower().replace("\\", "/")
    if any(lower_cleaned.startswith(prefix) for prefix in _FORBIDDEN_PREFIXES):
        raise ValueError(f"Access to system directory is forbidden: {source}")

    basename = PurePosixPath(lower_cleaned).name
    if basename in _FORBIDDEN_FILENAMES or basename.startswith(".env."):
        raise ValueError(f"Access to sensitive file is forbidden: {source}")

    configured_root = allowed_dir if allowed_dir is not None else getattr(settings, "INGEST_ALLOWED_DIR", None)
    if configured_root:
        root_path = Path(configured_root).resolve()
        candidate = Path(cleaned)
        resolved = (candidate if candidate.is_absolute() else (root_path / candidate)).resolve()
        if not resolved.is_relative_to(root_path):
            raise ValueError(f"Source path '{source}' is outside allowed ingestion directory")

    return cleaned


class KnowledgeService:

    def __init__(
        self,
        corpus_builder: CorpusBuilder,
        retrieval: Retrieval,
        tag_repo: TagRepository,
        knowledge_domain_repo: KnowledgeDomainRepository,
        config_bundle_repo: ConfigBundleRepository,
        document_repo: DocumentRepository | None = None,
    ):
        self.corpus_builder = corpus_builder
        self.retrieval = retrieval
        self.tag_repo = tag_repo
        self.domain_repo = knowledge_domain_repo
        self.config_bundle_repo = config_bundle_repo
        self.document_repo = document_repo

    async def ingest_file(
        self,
        source: str,
        document_type: DocumentType,
        knowledge_type: KnowledgeType,
        knowledge_pack_id: int,
    ) -> CorpusBuilderResult:
        safe_source = validate_safe_ingest_path(source)
        return await self.corpus_builder.build_from_path(
            source_paths=[safe_source],
            knowledge_pack_id=knowledge_pack_id,
            document_type=document_type,
            knowledge_type=knowledge_type,
        )

    async def ingest_from_web(
        self,
        query: str,
        document_type: DocumentType,
        knowledge_type: KnowledgeType,
        knowledge_pack_id: int,
    ) -> CorpusBuilderResult:
        return await self.corpus_builder.build_from_search(
            query=query,
            knowledge_pack_id=knowledge_pack_id,
            document_type=document_type,
            knowledge_type=knowledge_type,
        )

    async def ingest_from_llms_txt(
        self,
        url: str,
        document_type: DocumentType,
        knowledge_type: KnowledgeType,
        knowledge_pack_id: int,
        *,
        follow_links: bool = True,
        max_pages: int = 30,
    ) -> CorpusBuilderResult:
        return await self.corpus_builder.build_from_llms_txt(
            url=url,
            knowledge_pack_id=knowledge_pack_id,
            document_type=document_type,
            knowledge_type=knowledge_type,
            follow_links=follow_links,
            max_pages=max_pages,
        )

    async def ingest_from_github(
        self,
        repo: str,
        document_type: DocumentType,
        knowledge_type: KnowledgeType,
        knowledge_pack_id: int,
        *,
        branch: str = "main",
        docs_path: str = "docs",
        max_files: int = 50,
    ) -> CorpusBuilderResult:
        return await self.corpus_builder.build_from_github(
            repo=repo,
            knowledge_pack_id=knowledge_pack_id,
            document_type=document_type,
            knowledge_type=knowledge_type,
            branch=branch,
            docs_path=docs_path,
            max_files=max_files,
        )

    async def _resolve_pack_slugs(self, config_bundle_id: int) -> list[str]:
        config = await self.config_bundle_repo.get_unscoped_with_relations(config_bundle_id)
        if config is None:
            raise ValueError(f"ConfigBundle with id={config_bundle_id} does not exist")

        return [pack.slug for pack in config.knowledge_packs]

    async def search(
        self,
        query: str,
        limit: int,
        top_n: int,
        k: int,
        config_bundle_id: int,
    ) -> list[VectorSearchResult]:

        pack_slugs = await self._resolve_pack_slugs(config_bundle_id)

        if not pack_slugs:
            return []

        filters = SearchFilter(knowledge_packs=pack_slugs)
        return await self.retrieval.retrieve_hybrid(query, limit, top_n, k, filters)

    async def search_agentic(
        self,
        query: str,
        config_bundle_id: int,
    ) -> AgenticContext | None:

        pack_slugs = await self._resolve_pack_slugs(config_bundle_id)

        if not pack_slugs:
            return None

        return await self.retrieval.retrieve_agentic(query, knowledge_packs=pack_slugs)
    
    async def search_by_slugs(
        self,
        query: str,
        slugs: list[str],
        limit: int,
        top_n: int,
        k: int,
    ) -> list[VectorSearchResult]:
        if not slugs:
            return []
        filters = SearchFilter(knowledge_packs=list(slugs))
        return await self.retrieval.retrieve_hybrid(query, limit, top_n, k, filters)

    async def search_agentic_by_slugs(
        self,
        query: str,
        slugs: list[str],
    ) -> AgenticContext | None:
        if not slugs:
            return None
        return await self.retrieval.retrieve_agentic(query, knowledge_packs=list(slugs))