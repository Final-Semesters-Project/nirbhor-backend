"""
Queries for the "tap to stay visible" ping (FR-ACT-02). New file.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fcm_token import FCMToken
from app.models.provider_profile_model import ProviderProfile
from app.models.user_model import Role, User

# first ping once the provider has been inactive this long
STAY_VISIBLE_AFTER_DAYS = 15
# after this many inactive days we stop (probably gone / uninstalled)
STAY_VISIBLE_GIVE_UP_AFTER_DAYS = 90
STAY_VISIBLE_REPEAT_DAYS = 7        # at most one ping per provider per week
BATCH_LIMIT = 500                   # safety cap per run


@dataclass
class StayVisibleTarget:
    provider_id: UUID
    fcm_token: str
    preferred_lang: str


class StayVisibleRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_targets(self, now: datetime | None = None) -> list[StayVisibleTarget]:
        """
        Providers who should get a ping now:
        active, has a smartphone AND an FCM token, marked as available, inactive for 15-90 days,
        and not pinged during the last 7 days.
        """
        now = now or datetime.now(timezone.utc)
        stmt = (
            select(User.id, FCMToken.token, User.preferred_lang)
            .join(ProviderProfile, ProviderProfile.user_id == User.id)
            .join(FCMToken, FCMToken.user_id == User.id)
            .where(
                User.role == Role.PROVIDER,
                User.is_active.is_(True),
                ProviderProfile.has_smartphone.is_(True),
                ProviderProfile.is_available.is_(True),
                User.last_active_at <= now -
                timedelta(days=STAY_VISIBLE_AFTER_DAYS),
                User.last_active_at >= now -
                timedelta(days=STAY_VISIBLE_GIVE_UP_AFTER_DAYS),
                or_(
                    ProviderProfile.stay_visible_ping_sent_at.is_(None),
                    ProviderProfile.stay_visible_ping_sent_at <= now -
                    timedelta(days=STAY_VISIBLE_REPEAT_DAYS),
                ),
            )
            # recently active first: most likely to respond
            .order_by(User.last_active_at.desc())
            .limit(BATCH_LIMIT)
        )
        rows = (await self.db.execute(stmt)).all()
        return [StayVisibleTarget(r[0], r[1], r[2]) for r in rows]

    async def mark_pinged(self, provider_ids: list[UUID], now: datetime | None = None) -> None:
        """Records the ping time. The caller commits."""
        if not provider_ids:
            return
        now = now or datetime.now(timezone.utc)
        await self.db.execute(
            update(ProviderProfile)
            .where(ProviderProfile.user_id.in_(provider_ids))
            .values(stay_visible_ping_sent_at=now)
        )
