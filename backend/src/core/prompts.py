from dataclasses import dataclass
import hashlib


@dataclass(frozen=True)
class PromptSpec:
    """Versioned system-prompt metadata for LLMOps tracking and auditability."""

    name: str
    version: str
    sha256: str
    text: str


_PROMPT_REGISTRY: dict[str, PromptSpec] = {}


def prompt_fingerprint(text: str) -> str:
    """Returns the first 12 hex characters of the normalized prompt's SHA-256 digest."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def register_prompt(name: str, version: str, text: str) -> PromptSpec:
    """Registers a versioned system prompt in the in-memory prompt catalog."""
    spec = PromptSpec(
        name=name,
        version=version,
        sha256=prompt_fingerprint(text),
        text=text,
    )
    _PROMPT_REGISTRY[name] = spec
    return spec


def get_prompt_spec(name: str) -> PromptSpec | None:
    return _PROMPT_REGISTRY.get(name)


def list_prompt_specs() -> dict[str, PromptSpec]:
    return dict(_PROMPT_REGISTRY)
