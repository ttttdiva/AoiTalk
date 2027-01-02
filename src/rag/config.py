"""
RAG configuration management.
"""

import os
import math
from typing import List, Optional, Dict, Any
from dataclasses import dataclass, field
import yaml

from src.runtime_paths import HOME_ROOT
from .embedding_cache import resolve_embedding_cache


DEFAULT_COLLECTION_NAME = "aoitalk_knowledge"


def get_project_collection_name(project_id: Optional[str] = None) -> str:
    """Get the internal shared Knowledge Index collection name.
    
    Args:
        project_id: Ignored. Filtering is handled through payload metadata.
        
    Returns:
        Shared internal collection name.
    """
    return DEFAULT_COLLECTION_NAME


@dataclass
class QdrantConfig:
    """Qdrant connection configuration."""
    host: str = "localhost"
    port: int = 6333
    collection_name: str = DEFAULT_COLLECTION_NAME
    api_key: Optional[str] = None
    local_path: Optional[str] = None  # If set, use local file storage instead of server
    mode: str = "external"  # local-managed explicitly owns a local server (docker or native)
    image: Optional[str] = None  # qdrant/qdrant:v1.16.3@sha256:<verified digest>
    storage_path: Optional[str] = None  # Existing absolute path inside Docker's host
    wsl_distribution: Optional[str] = None  # Required only for Windows + WSL Docker
    runtime: str = "docker"  # docker | native (Windows qdrant.exe)
    binary: Optional[str] = None  # Native only: absolute path to qdrant.exe

    def __post_init__(self) -> None:
        # qdrant-client switches to HTTPS whenever ``api_key`` is not None, so a
        # blank key saved by a settings UI ("") would make every request speak
        # TLS to the plain-HTTP local server (SSL WRONG_VERSION_NUMBER).  Blank
        # means "no API key".
        if isinstance(self.api_key, str):
            self.api_key = self.api_key.strip() or None

    def get_collection_name_for_project(self, project_id: Optional[str] = None) -> str:
        """Get collection name for a specific project.
        
        Args:
            project_id: Project UUID string. If None, returns default collection.
            
        Returns:
            Collection name
        """
        return get_project_collection_name(project_id)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'QdrantConfig':
        return cls(
            host=data.get('host', cls.host),
            port=data.get('port', cls.port),
            collection_name=data.get('collection_name', DEFAULT_COLLECTION_NAME),
            api_key=data.get('api_key'),
            local_path=data.get('local_path'),  # None = server, path = embedded
            mode=data.get('mode', 'external'),
            image=data.get('image'),
            storage_path=data.get('storage_path'),
            wsl_distribution=data.get('wsl_distribution'),
            runtime=data.get('runtime', 'docker'),
            binary=data.get('binary'),
        )


@dataclass
class EmbeddingConfig:
    """One fixed embedding model; only runtime placement is configurable."""
    batch_size: int = 8
    device: str = "auto"
    cache_dir: Optional[str] = None
    local_files_only: bool = True
    worker_python: Optional[str] = None
    request_timeout_seconds: float = 180.0
    # Cold model load (the worker's ``initialize``). It is measured separately
    # from inference: a contended cold start on a slow cache disk took 150s+ and
    # a timeout discards all load progress, so a single 180s allowance for both
    # could never let such a start finish.
    startup_timeout_seconds: float = 600.0
    idle_timeout_seconds: float = 300.0  # Zero keeps the worker until manual release/close.
    # Per-process commit limit of the worker (GiB; 0 disables). Measured steady state is
    # 4-5 GiB and one 8192-token text peaks near 8 GiB; an unbounded request once committed 195 GiB.
    worker_commit_limit_gb: float = 16.0

    def __post_init__(self):
        self.cache_dir = resolve_embedding_cache(self.cache_dir)
        if not math.isfinite(self.idle_timeout_seconds) or self.idle_timeout_seconds < 0:
            raise ValueError("idle_timeout_seconds must be finite and non-negative")
        if not math.isfinite(self.startup_timeout_seconds) or self.startup_timeout_seconds <= 0:
            raise ValueError("startup_timeout_seconds must be finite and positive")
        if not math.isfinite(self.worker_commit_limit_gb) or self.worker_commit_limit_gb < 0:
            raise ValueError("worker_commit_limit_gb must be finite and non-negative")

    @property
    def model(self) -> str:
        from .embedding_identity import MODEL_ID
        return MODEL_ID

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'EmbeddingConfig':
        # Retired model/fallback keys cannot select another dense encoder.
        return cls(
            batch_size=max(1, int(data.get('batch_size', cls.batch_size))),
            device=data.get('device', cls.device),
            cache_dir=data.get('cache_dir'),
            local_files_only=bool(data.get('local_files_only', True)),
            worker_python=data.get('worker_python') or os.environ.get('AOITALK_EMBEDDING_WORKER_PYTHON'),
            request_timeout_seconds=max(1.0, float(data.get('request_timeout_seconds',180))),
            startup_timeout_seconds=max(
                1.0, float(data.get('startup_timeout_seconds', cls.startup_timeout_seconds))
            ),
            idle_timeout_seconds=float(data.get('idle_timeout_seconds', cls.idle_timeout_seconds)),
            worker_commit_limit_gb=float(data.get('worker_commit_limit_gb', cls.worker_commit_limit_gb)),
        )


@dataclass
class RerankerConfig:
    """Reranker model configuration."""
    model: str = "BAAI/bge-reranker-v2-m3"
    top_n: int = 5
    device: str = "cuda"
    allow_cpu_fallback: bool = True
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'RerankerConfig':
        return cls(
            model=data.get('model', cls.model),
            top_n=data.get('top_n', cls.top_n),
            device=data.get('device', cls.device),
            allow_cpu_fallback=data.get(
                'allow_cpu_fallback', cls.allow_cpu_fallback
            )
        )


@dataclass
class ChunkingConfig:
    """Document chunking configuration."""
    chunk_size: int = 512
    chunk_overlap: int = 50
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'ChunkingConfig':
        return cls(
            chunk_size=data.get('chunk_size', cls.chunk_size),
            chunk_overlap=data.get('chunk_overlap', cls.chunk_overlap)
        )


@dataclass
class SearchConfig:
    """Search configuration."""
    top_k: int = 20  # Initial retrieval count from Qdrant
    top_n: int = 5   # Final count after reranking
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'SearchConfig':
        return cls(
            top_k=data.get('top_k', cls.top_k),
            top_n=data.get('top_n', cls.top_n)
        )


@dataclass
class IndexingConfig:
    """Indexing performance configuration."""
    batch_size: int = 64  # Number of chunks to embed at once
    max_concurrent_files: int = 10  # Max files to read concurrently
    progress_interval: int = 100  # Log progress every N chunks
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'IndexingConfig':
        return cls(
            batch_size=data.get('batch_size', cls.batch_size),
            max_concurrent_files=data.get('max_concurrent_files', cls.max_concurrent_files),
            progress_interval=data.get('progress_interval', cls.progress_interval)
        )


@dataclass
class SourceConfig:
    """Source document configuration."""
    directories: List[str] = field(default_factory=list)
    include_patterns: List[str] = field(default_factory=lambda: ["*.md", "*.txt", "*.pdf"])
    exclude_patterns: List[str] = field(default_factory=lambda: [".*", "__pycache__"])
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'SourceConfig':
        # Default values for list fields
        default_include = ["*.md", "*.txt", "*.pdf"]
        default_exclude = [".*", "__pycache__"]
        
        return cls(
            directories=data.get('directories', []),
            include_patterns=data.get('include_patterns', default_include),
            exclude_patterns=data.get('exclude_patterns', default_exclude)
        )


@dataclass
class RagConfig:
    """Main RAG configuration."""
    docs_enabled: bool = True  # Docs graph (KnowledgeNode) semantic index; on unless disabled
    docs_collection_name: str = "aoitalk_docs"
    qdrant: QdrantConfig = field(default_factory=QdrantConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    reranker: RerankerConfig = field(default_factory=RerankerConfig)
    chunking: ChunkingConfig = field(default_factory=ChunkingConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    source: SourceConfig = field(default_factory=SourceConfig)
    indexing: IndexingConfig = field(default_factory=IndexingConfig)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'RagConfig':
        return cls(
            docs_enabled=data.get('docs_enabled', True),
            docs_collection_name=data.get('docs_collection_name', 'aoitalk_docs'),
            qdrant=QdrantConfig.from_dict(data.get('qdrant', {})),
            embedding=EmbeddingConfig.from_dict(data.get('embedding', {})),
            reranker=RerankerConfig.from_dict(data.get('reranker', {})),
            chunking=ChunkingConfig.from_dict(data.get('chunking', {})),
            search=SearchConfig.from_dict(data.get('search', {})),
            source=SourceConfig.from_dict(data.get('source', {})),
            indexing=IndexingConfig.from_dict(data.get('indexing', {}))
        )
    
    @classmethod
    def from_yaml(cls, config_path: str) -> 'RagConfig':
        """Load configuration from the DB-backed app config."""
        from ..config import Config
        config_data = Config(config_path).config
        rag_config = config_data.get('rag', {})
        return cls.from_dict(rag_config)


# Global config instance
_rag_config: Optional[RagConfig] = None


def get_rag_config(config_path: Optional[str] = None) -> RagConfig:
    """Get or create global RAG config instance.
    
    Args:
        config_path: Path to config.yaml (only used on first call)
        
    Returns:
        RagConfig instance
    """
    global _rag_config
    
    if _rag_config is None:
        if config_path is None:
            config_path = str(HOME_ROOT / "config/config.yaml")

        _rag_config = RagConfig.from_yaml(config_path)
    
    return _rag_config
