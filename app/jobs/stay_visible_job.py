"""
"Tap to stay visible" job.

If the provider is inactive for 15 days, they start losing search ranking, so we send them a free FCM push. Tapping it opens the
app, the app makes an authenticated request, and the last_active_at middleware refreshes their timestamp.
"""
import asyncio
from loguru import logger
from app.db.session import AsyncSessionLocal
from app.jobs.stay_visible_repository import StayVisibleRepository
from app.services.notification_service import NotificationService


async def send_stay_visible_pings() -> None:
    """Runs once a day at 10:00 (Bangladesh time)."""
    async with AsyncSessionLocal() as db:
        repo = StayVisibleRepository(db)
        targets = await repo.get_targets()

        if not targets:
            logger.debug("Stay-visible job: nobody to ping")
            return

        sent_ids = []
        # a provider with 2 token rows must still get only ONE ping
        seen = set()
        for target in targets:
            if target.provider_id in seen:
                continue
            seen.add(target.provider_id)

            ok = await NotificationService.send_stay_visible_ping(
                fcm_token=target.fcm_token,
                preferred_lang=target.preferred_lang,
                provider_id=target.provider_id,
            )
            if ok:
                sent_ids.append(target.provider_id)
            # tiny pause: be gentle with FCM and the event loop
            await asyncio.sleep(0.05)

        # Only providers whose push FCM accepted are marked. A failed send is retried tomorrow;
        # a dead token was already deleted by NotificationService (FR-NOTIF-03), so it drops out by itself.
        if sent_ids:
            await repo.mark_pinged(sent_ids)
            await db.commit()

        logger.info(
            f"Stay-visible job: {len(sent_ids)}/{len(seen)} pings sent")
