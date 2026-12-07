import asyncio
import logging

from passlib.context import CryptContext
from sqlalchemy import select

from src.config import settings
from src.db.db_connection import AsyncSessionLocal, dispose_engine
from src.db.enums.user_role import UserRole
from src.db.models.agent_profiles import AgentProfile
from src.db.models.config_bundle_agents import ConfigBundleAgent
from src.db.models.config_bundle_knowledge_packs import ConfigBundleKnowledgePack
from src.db.models.config_bundles import ConfigBundle
from src.db.models.knowledge_domains import KnowledgeDomain
from src.db.models.knowledge_packs import KnowledgePack
from src.db.models.users import User

logger = logging.getLogger("demo_seed")
password_context = CryptContext(schemes=["bcrypt"], deprecated=["auto"])

DEMO_DOMAINS = (
    ("software-architecture", "Software Architecture", "Architecture and system design."),
    ("linux-kernel", "Linux Kernel", "Linux kernel architecture and driver development."),
    ("python-backend", "Python Backend", "Python services, APIs, and backend engineering."),
    ("rag-llm", "RAG and LLM Systems", "Retrieval augmented generation and LLM applications."),
)

DEMO_PACKS = (
    ("linux-kernel-reference", "Linux Kernel Reference", "linux-kernel", "Reference material on Linux kernel architecture and driver development."),
    ("python-backend-pack", "Python Backend Pack", "python-backend", "Reference material for Python APIs and backend services."),
    ("rag-llm-pack", "RAG and LLM Pack", "rag-llm", "Reference material on retrieval, grounding, and LLM evaluation."),
)

BUNDLE_NAME = "MVP Demo Bundle"


def _validate_demo_credentials(email: str | None, password: str | None) -> tuple[str, str]:
    if not email or not password:
        raise SystemExit(
            "Set DEMO_ADMIN_EMAIL and DEMO_ADMIN_PASSWORD in the repository-root .env first."
        )
    if len(password) < 8 or not any(c.isupper() for c in password) or not any(
        c.islower() for c in password
    ) or not any(c.isdigit() for c in password):
        raise SystemExit(
            "DEMO_ADMIN_PASSWORD must be at least 8 characters and contain uppercase, lowercase, and a digit."
        )
    return email.strip().lower(), password


async def _ensure_admin(session, email: str, password: str) -> User:
    user = await session.scalar(select(User).where(User.email == email))
    if user is not None:
        if not user.is_admin:
            raise RuntimeError(
                f"{email} already exists but is not an admin; refusing to change its role."
            )
        return user

    username = settings.DEMO_ADMIN_USERNAME.strip()
    name_taken = await session.scalar(select(User.id).where(User.username == username))
    if name_taken is not None:
        raise RuntimeError(
            f"Demo username '{username}' is already in use; set DEMO_ADMIN_USERNAME explicitly."
        )
    user = User(
        username=username,
        email=email,
        password_hash=password_context.hash(password),
        role=UserRole.ADMIN,
    )
    session.add(user)
    await session.flush()
    return user


async def _ensure_demo_catalog(session) -> tuple[list[KnowledgePack], AgentProfile]:
    domains: dict[str, KnowledgeDomain] = {}
    for slug, name, description in DEMO_DOMAINS:
        domain = await session.scalar(
            select(KnowledgeDomain).where(KnowledgeDomain.slug == slug)
        )
        if domain is None:
            domain = KnowledgeDomain(slug=slug, name=name, description=description)
            session.add(domain)
            await session.flush()
        domains[slug] = domain

    packs: list[KnowledgePack] = []
    for slug, name, domain_slug, description in DEMO_PACKS:
        pack = await session.scalar(select(KnowledgePack).where(KnowledgePack.slug == slug))
        if pack is None:
            pack = KnowledgePack(
                slug=slug,
                name=name,
                domain_id=domains[domain_slug].id,
                description=description,
            )
            session.add(pack)
            await session.flush()
        packs.append(pack)

    agent = await session.scalar(
        select(AgentProfile).where(
            AgentProfile.is_neutral.is_(True), AgentProfile.archived_at.is_(None)
        )
    )
    if agent is None:
        agent = AgentProfile(
            agent_name="MVP Demo Agent",
            description="A neutral profile for the repeatable product demo.",
            is_neutral=True,
        )
        session.add(agent)
        await session.flush()
    return packs, agent


async def seed_demo() -> None:
    email, password = _validate_demo_credentials(
        settings.DEMO_ADMIN_EMAIL, settings.DEMO_ADMIN_PASSWORD
    )
    async with AsyncSessionLocal() as session:
        async with session.begin():
            admin = await _ensure_admin(session, email, password)
            packs, agent = await _ensure_demo_catalog(session)

            bundle = await session.scalar(
                select(ConfigBundle).where(
                    ConfigBundle.user_id == admin.id,
                    ConfigBundle.name == BUNDLE_NAME,
                )
            )
            if bundle is None:
                bundle = ConfigBundle(
                    user_id=admin.id,
                    agent_id=agent.id,
                    name=BUNDLE_NAME,
                    description="Starter bundle for the end-to-end MVP demo.",
                )
                session.add(bundle)
                await session.flush()

            agent_link = await session.get(
                ConfigBundleAgent, (bundle.id, agent.id)
            )
            if agent_link is None:
                session.add(ConfigBundleAgent(config_bundle_id=bundle.id, agent_id=agent.id))

            for pack in packs:
                link = await session.get(
                    ConfigBundleKnowledgePack, (bundle.id, pack.id)
                )
                if link is None:
                    session.add(
                        ConfigBundleKnowledgePack(
                            config_bundle_id=bundle.id,
                            knowledge_pack_id=pack.id,
                        )
                    )

            await session.flush()
            summary = {
                "admin_id": admin.id,
                "admin_email": admin.email,
                "bundle_id": bundle.id,
                "bundle_name": bundle.name,
                "agent_id": agent.id,
                "packs": [pack.slug for pack in packs],
            }

    print("Demo seed is ready (safe to run again; it does not reset existing data):")
    for key, value in summary.items():
        print(f"  {key}: {value}")


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        await seed_demo()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
