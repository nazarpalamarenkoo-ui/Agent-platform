from datetime import datetime, timedelta, timezone
import logging

from qdrant_client.models import PointIdsList
from sqlalchemy import delete, or_, select

from src.config import settings
from src.db.db_connection import AsyncSessionLocal
from src.db.models.background_jobs import BackgroundJob, JobStatus
from src.db.models.device_code import DeviceCode
from src.db.models.document_chunks import DocumentChunk
from src.db.models.notification import Notification

logger = logging.getLogger(__name__)


async def cleanup_stale_records(
    ctx: dict,
    *,
    job_retention_days: int = 30,
    notification_retention_days: int = 30,
    device_retention_days: int = 7,
) -> dict[str, int]:
    """Daily retention task that prunes old finished jobs, expired/revoked devices, and old read notifications."""
    now = datetime.now(timezone.utc)
    jobs_cutoff = now - timedelta(days=job_retention_days)
    notif_cutoff = now - timedelta(days=notification_retention_days)
    device_cutoff = now - timedelta(days=device_retention_days)

    session_factory = ctx.get("session_factory") or AsyncSessionLocal
    async with session_factory() as session:
        jobs_res = await session.execute(
            delete(BackgroundJob).where(
                BackgroundJob.status.in_([JobStatus.DONE.value, JobStatus.FAILED.value]),
                BackgroundJob.created_at < jobs_cutoff,
            )
        )
        devices_res = await session.execute(
            delete(DeviceCode).where(
                or_(
                    DeviceCode.expires_at < device_cutoff,
                    DeviceCode.revoked_at < device_cutoff,
                )
            )
        )
        notifs_res = await session.execute(
            delete(Notification).where(
                Notification.read_at.is_not(None),
                Notification.read_at < notif_cutoff,
            )
        )
        await session.commit()

    summary = {
        "deleted_jobs": int(jobs_res.rowcount or 0),
        "deleted_devices": int(devices_res.rowcount or 0),
        "deleted_notifications": int(notifs_res.rowcount or 0),
    }
    logger.info("Retention cleanup completed: %s", summary)
    return summary


async def reconcile_qdrant_orphans(
    ctx: dict,
    *,
    collection_name: str | None = None,
    batch_size: int = 256,
) -> dict[str, int]:
    """Scans Qdrant point IDs in batches and removes orphan vectors missing from PostgreSQL document_chunks."""
    qdrant = ctx.get("qdrant")
    if qdrant is None:
        return {"scanned": 0, "deleted_orphans": 0}

    target_collection = collection_name or settings.QDRANT_COLLECTION
    if not await qdrant.collection_exists(target_collection):
        return {"scanned": 0, "deleted_orphans": 0}

    session_factory = ctx.get("session_factory") or AsyncSessionLocal
    scanned = 0
    deleted_orphans = 0
    offset = None

    while True:
        points, next_offset = await qdrant.scroll(
            collection_name=target_collection,
            limit=batch_size,
            offset=offset,
            with_payload=False,
            with_vectors=False,
        )
        if not points:
            break

        batch_ids = [str(p.id) for p in points]
        scanned += len(batch_ids)

        async with session_factory() as session:
            result = await session.execute(
                select(DocumentChunk.qdrant_point_id).where(
                    DocumentChunk.qdrant_point_id.in_(batch_ids)
                )
            )
            existing_ids = set(result.scalars().all())

        orphan_ids = [pid for pid in batch_ids if pid not in existing_ids]
        if orphan_ids:
            await qdrant.delete(
                collection_name=target_collection,
                points_selector=PointIdsList(points=orphan_ids),
            )
            deleted_orphans += len(orphan_ids)

        if next_offset is None:
            break
        offset = next_offset

    summary = {"scanned": scanned, "deleted_orphans": deleted_orphans}
    logger.info("Qdrant orphan reconciliation completed: %s", summary)
    return summary
