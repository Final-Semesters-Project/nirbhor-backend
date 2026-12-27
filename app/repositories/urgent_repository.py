from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from uuid import UUID
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from app.models.fcm_token import FCMToken
from app.models.provider_profile_model import ProviderProfile
from app.models.provider_skill_link_model import ProviderSkillLink
from app.models.skill_model import Skill
from app.models.urgent_broadcast_model import BroadcastStatus, UrgentBroadcast
from geoalchemy2.functions import ST_DWithin, ST_MakePoint, ST_SetSRID
from geoalchemy2 import Geography

from app.models.user_model import User


@dataclass
class BroadcastClaimNotificationData:
    """Everything needed to notify the seeker after a successful claim."""
    seeker_fcm_tokens: list[str]
    seeker_preferred_lang: str
    provider_name_en: str
    provider_name_bn: str


@dataclass
class BroadcastCompletedNotificationData:
    """Everything needed to notify the seeker + Provider after a completion."""
    seeker_fcm_token: str | None
    provider_fcm_token: str | None
    seeker_preferred_lang: str
    provider_preferred_lang: str
    provider_name_en: str
    provider_name_bn: str
    seeker_name_en: str
    seeker_name_bn: str


class UrgentBroadcastRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create_broadcast(
        self,
        seeker_id: UUID,
        skill_id: int,
        latitude: float,
        longitude: float,
    ) -> UrgentBroadcast:
        point = ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)
        broadcast = UrgentBroadcast(
            seeker_id=seeker_id,
            skill_id=skill_id,
            location=point,
            status=BroadcastStatus.BROADCASTING,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        self.db.add(broadcast)
        await self.db.flush()
        return broadcast

    async def get_nearby_fcm_tokens(
        self,
        latitude: float,
        longitude: float,
        skill_id: int,
        radius_km: int = 3
    ) -> list[tuple[str, str]]:
        """
        Find FCM tokens for providers within radius_km who have smartphones.
        Returns (token, preferred language) pairs for batch FCM sends.
        """
        seeker_point = ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)
        radius_m = radius_km * 1000

        result = await self.db.execute(
            select(FCMToken.token, User.preferred_lang)
            # FCMToken → ProviderProfile (same user_id)
            .join(ProviderProfile, FCMToken.user_id == ProviderProfile.user_id)
            # ProviderProfile → User (to check is_active)
            .join(User, User.id == ProviderProfile.user_id)
            # ProviderProfile → ProviderSkillLink (filter by skill)
            .join(
                ProviderSkillLink,
                ProviderSkillLink.provider_id == ProviderProfile.user_id,
            )
            # only providers with this skill
            .where(ProviderSkillLink.skill_id == skill_id)
            .where(ProviderProfile.has_smartphone == True)
            .where(ProviderProfile.is_available == True)
            .where(User.is_active == True)
            .where(
                ST_DWithin(
                    ProviderProfile.base_location.cast(Geography),
                    seeker_point.cast(Geography),
                    radius_m,
                )
            )
            .where(
                ST_DWithin(
                    ProviderProfile.base_location.cast(Geography),
                    seeker_point.cast(Geography),
                    ProviderProfile.working_radius_km * 1000
                )
            )
            # Deduplicate — a provider with multiple skills would appear multiple times
            .distinct(FCMToken.token)
        )
        return [
            (row.token, row.preferred_lang or "bn")
            for row in result.all()
        ]

    async def claim_a_broadcast_by_provider(
        self,
        broadcast_id: UUID,
        provider_id: UUID,
    ) -> tuple[UrgentBroadcast | None, bool]:
        """
        Atomic claim with pessimistic lock (FOR UPDATE).
        Returns (broadcast, just_claimed):
        - (None, False)      broadcast does not exist
        - (broadcast, False) status was not BROADCASTING (already claimed / expired / cancelled / completed) -- caller decides which error to raise
        - (broadcast, True)  THIS transaction moved BROADCASTING -> CLAIMED
        """
        # with_for_update() locks the row until this transaction commits
        result = await self.db.execute(
            select(UrgentBroadcast)
            .where(UrgentBroadcast.id == broadcast_id)
            .with_for_update()
        )
        broadcast = result.scalar_one_or_none()

        if not broadcast:
            return None, False

        if broadcast.status != BroadcastStatus.BROADCASTING:
            # Already claimed or expired — return the broadcast so the service
            # can produce the right error message
            return broadcast, False

        broadcast.status = BroadcastStatus.CLAIMED
        broadcast.claimed_by_provider_id = provider_id
        await self.db.flush()

        return broadcast, True

    async def get_by_id_for_update(
        self, broadcast_id: UUID
    ) -> UrgentBroadcast | None:
        result = await self.db.execute(
            select(UrgentBroadcast)
            .where(UrgentBroadcast.id == broadcast_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def complete_a_broadcast(
        self,
        broadcast_id: UUID
    ) -> tuple[UrgentBroadcast | None, bool]:
        """
        Atomic completion with pessimistic row lock (FOR UPDATE).
        Returns (broadcast, just_completed):
          - (None, False) if broadcast does not exist
          - (broadcast, False) if status was not CLAIMED (already completed, cancelled, expired, or still broadcasting)
          - (broadcast, True) if this transaction transitioned CLAIMED -> COMPLETED
        """
        # with_for_update() locks the row until this transaction commits
        result = await self.db.execute(
            select(UrgentBroadcast)
            .where(UrgentBroadcast.id == broadcast_id)
            .with_for_update()
        )
        broadcast = result.scalar_one_or_none()

        if not broadcast:
            return None, False

        if broadcast.status != BroadcastStatus.CLAIMED:
            return broadcast, False

        broadcast.status = BroadcastStatus.COMPLETED
        broadcast.completed_at = datetime.now(timezone.utc)

        await self.db.flush()

        return broadcast, True

    async def get_claim_notification_data(
        self,
        seeker_id: UUID,
        provider_id: UUID,
    ) -> BroadcastClaimNotificationData | None:
        """
        Fetch seeker FCM token + provider name in one query.
        Called only after a successful claim — not on 409 or 404 paths.
        """
        SeekerUser = aliased(User, name="seeker_user")
        ProviderUser = aliased(User, name="provider_user")
        SeekerFCM = aliased(FCMToken, name="seeker_fcm")

        result = await self.db.execute(
            select(
                SeekerFCM.token.label("seeker_fcm_token"),
                SeekerUser.preferred_lang.label("seeker_preferred_lang"),
                ProviderUser.name_en.label("provider_name_en"),
                ProviderUser.name_bn.label("provider_name_bn"),
            )
            .select_from(SeekerUser)
            .join(ProviderUser, ProviderUser.id == provider_id)
            .outerjoin(
                SeekerFCM,
                (SeekerFCM.user_id == SeekerUser.id)
                & SeekerFCM.token.is_not(None),
            )
            .where(SeekerUser.id == seeker_id)
        )

        rows = result.all()
        if not rows:
            return None

        return BroadcastClaimNotificationData(
            seeker_fcm_tokens=[
                row.seeker_fcm_token
                for row in rows
                if row.seeker_fcm_token
            ],
            seeker_preferred_lang=rows[0].seeker_preferred_lang or "bn",
            provider_name_en=rows[0].provider_name_en,
            provider_name_bn=(
                rows[0].provider_name_bn or rows[0].provider_name_en
            ),
        )

    async def get_completed_notification_data(
        self,
        seeker_id: UUID,
        provider_id: UUID,
    ) -> BroadcastCompletedNotificationData | None:
        """
        Fetch seeker + provider names, languages, and FCM tokens in one query
        using distinct aliases for both users and both FCM token joins.
        """
        SeekerUser = aliased(User, name="seeker_user")
        ProviderUser = aliased(User, name="provider_user")
        SeekerFCM = aliased(FCMToken, name="seeker_fcm")
        ProviderFCM = aliased(FCMToken, name="provider_fcm")

        result = await self.db.execute(
            select(
                SeekerFCM.token.label("seeker_fcm_token"),
                ProviderFCM.token.label("provider_fcm_token"),
                SeekerUser.preferred_lang.label("seeker_preferred_lang"),
                ProviderUser.preferred_lang.label("provider_preferred_lang"),
                ProviderUser.name_en.label("provider_name_en"),
                ProviderUser.name_bn.label("provider_name_bn"),
                SeekerUser.name_en.label("seeker_name_en"),
                SeekerUser.name_bn.label("seeker_name_bn"),
            )
            .select_from(SeekerUser)
            # Get provider user row
            .join(ProviderUser, ProviderUser.id == provider_id)
            .outerjoin(
                SeekerFCM,
                (SeekerFCM.user_id == SeekerUser.id) & SeekerFCM.token.is_not(None)
            )
            .outerjoin(
                ProviderFCM,
                (ProviderFCM.user_id == ProviderUser.id) & ProviderFCM.token.is_not(None)
            ).where(SeekerUser.id == seeker_id)
        )

        row = result.first()
        if not row:
            return None

        return BroadcastCompletedNotificationData(
            seeker_fcm_token=row.seeker_fcm_token,
            provider_fcm_token=row.provider_fcm_token,
            seeker_preferred_lang=row.seeker_preferred_lang or "bn",
            provider_preferred_lang=row.provider_preferred_lang or "bn",
            provider_name_en=row.provider_name_en,
            provider_name_bn=row.provider_name_bn or row.provider_name_en,
            seeker_name_en=row.seeker_name_en,
            seeker_name_bn=row.seeker_name_bn or row.seeker_name_en,
        )

    async def get_broadcast_by_id(self, broadcast_id: UUID) -> UrgentBroadcast | None:
        """Fetch a broadcast for the detail view."""
        result = await self.db.execute(
            select(UrgentBroadcast).where(UrgentBroadcast.id == broadcast_id).where(
                UrgentBroadcast.status != BroadcastStatus.EXPIRED).where(UrgentBroadcast.status.notin_([BroadcastStatus.EXPIRED, BroadcastStatus.CANCELLED]))
        )
        return result.scalar_one_or_none()

    async def expire_stale_broadcasts(self) -> list[tuple[str, str]]:
        """
        Mark all BROADCASTING rows past expires_at as EXPIRED.
        Returns list of (fcm_token, preferred_lang) tuples for expired seekers.
        Called by APScheduler every minute.

        Why two statements instead of CTE?
        SQLAlchemy 2.0 async does not support UPDATE...RETURNING chained as CTE
        in the same select. Two statements in the same transaction is correct,
        readable, and still atomic — no other transaction sees partial state.
        """
        from sqlalchemy import update
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)

        # Step 1: Update and get seeker_ids of expired broadcasts
        update_result = await self.db.execute(
            update(UrgentBroadcast)
            .where(UrgentBroadcast.status == BroadcastStatus.BROADCASTING)
            .where(UrgentBroadcast.expires_at < now)
            .values(status=BroadcastStatus.EXPIRED)
            .returning(UrgentBroadcast.seeker_id)
        )
        seeker_ids = [row.seeker_id for row in update_result.all()]

        if not seeker_ids:
            return []

        # Step 2: Fetch FCM tokens + language for those seekers in one query
        token_result = await self.db.execute(
            select(FCMToken.token, User.preferred_lang)
            .join(User, FCMToken.user_id == User.id)
            .where(FCMToken.user_id.in_(seeker_ids))
            .where(FCMToken.token.is_not(None))
        )

        # result.all() returns list of Row objects — unpack as tuples
        return [(row.token, row.preferred_lang or "bn") for row in token_result.all()]

    async def get_broadcast_status(
        self, broadcast_id: UUID
    ) -> dict | None:
        """Fetch broadcast + claimed provider name if claimed."""
        from app.models.user_model import User as UserModel

        ClaimedProvider = aliased(UserModel, name="claimed_provider")

        result = await self.db.execute(
            select(UrgentBroadcast, ClaimedProvider.name_en.label("claimed_name"))
            .outerjoin(
                ClaimedProvider,
                UrgentBroadcast.claimed_by_provider_id == ClaimedProvider.id,
            )
            .where(UrgentBroadcast.id == broadcast_id)
        )
        row = result.first()
        if not row:
            return None

        broadcast, claimed_name = row

        seconds_remaining = max(
            0,
            int((broadcast.expires_at - datetime.now(timezone.utc)).total_seconds())
        )

        return {
            "broadcast_id": broadcast.id,
            "status": broadcast.status,
            "expires_at": broadcast.expires_at,
            "claimed_by_name": claimed_name,
            "seconds_remaining": seconds_remaining,
            # "claimed_at": None,  # add claimed_at column to model if needed
        }

    async def cancel_broadcast(
        self,
        broadcast_id: UUID,
        seeker_id: UUID,
    ) -> bool:
        result = await self.db.execute(
            update(UrgentBroadcast)
            .where(
                UrgentBroadcast.id == broadcast_id,
                UrgentBroadcast.seeker_id == seeker_id,
                UrgentBroadcast.status == BroadcastStatus.BROADCASTING,
            )
            .values(status=BroadcastStatus.CANCELLED)
            .returning(UrgentBroadcast.id)
        )
        return result.scalar_one_or_none() is not None

    def _skill_name_col(self, lang: str):
        return Skill.name_bn if lang == "bn" else Skill.name_en

    def get_seeker_broadcasts_stmt(
        self, seeker_id: UUID, lang: str,
        status: BroadcastStatus | None = None,
        active_only: bool = False
    ):
        ClaimedProvider = aliased(User, name="claimed_provider")
        provider_name = (func.coalesce(ClaimedProvider.name_bn, ClaimedProvider.name_en)
                         if lang == "bn" else ClaimedProvider.name_en)
        stmt = (
            select(
                UrgentBroadcast,
                self._skill_name_col(lang).label("skill_name"),
                provider_name.label("provider_name"),
                ClaimedProvider.phone_en.label("provider_phone"),
            )
            .join(Skill, Skill.id == UrgentBroadcast.skill_id)
            .outerjoin(ClaimedProvider, ClaimedProvider.id == UrgentBroadcast.claimed_by_provider_id)
            .where(UrgentBroadcast.seeker_id == seeker_id)
            .order_by(UrgentBroadcast.created_at.desc(), UrgentBroadcast.id.desc())
        )
        if active_only:
            stmt = stmt.where(UrgentBroadcast.status.in_(
                [BroadcastStatus.BROADCASTING, BroadcastStatus.CLAIMED]))
        elif status:
            stmt = stmt.where(UrgentBroadcast.status == status)
        return stmt

    def get_provider_broadcasts_stmt(
        self, provider_id: UUID, lang: str,
        status: BroadcastStatus | None = None,
        active_only: bool = False
    ):
        SeekerUser = aliased(User, name="seeker_user")
        seeker_name = (func.coalesce(SeekerUser.name_bn, SeekerUser.name_en)
                       if lang == "bn" else SeekerUser.name_en)
        stmt = (
            select(
                UrgentBroadcast,
                self._skill_name_col(lang).label("skill_name"),
                seeker_name.label("seeker_name"),
                SeekerUser.phone_en.label("seeker_phone"),
            )
            .join(Skill, Skill.id == UrgentBroadcast.skill_id)
            .join(SeekerUser, SeekerUser.id == UrgentBroadcast.seeker_id)
            .where(UrgentBroadcast.claimed_by_provider_id == provider_id)
            .order_by(UrgentBroadcast.created_at.desc(), UrgentBroadcast.id.desc())
        )
        if active_only:
            stmt = stmt.where(UrgentBroadcast.status ==
                              BroadcastStatus.CLAIMED)
        elif status:
            stmt = stmt.where(UrgentBroadcast.status == status)
        return stmt

    async def cancel_claimed_broadcast_by_provider(
        self, broadcast_id: UUID, provider_id: UUID,
    ) -> tuple[UrgentBroadcast | None, bool]:
        """
        Locks the row (same pessimistic lock as claim). Cancels only if the broadcast
        is CLAIMED by this provider. Returns (broadcast, changed).
        None means not found or not this provider's job.
        """
        result = await self.db.execute(
            select(UrgentBroadcast)
            .where(UrgentBroadcast.id == broadcast_id)
            .with_for_update()
        )
        broadcast = result.scalar_one_or_none()
        if not broadcast or broadcast.claimed_by_provider_id != provider_id:
            return None, False
        if broadcast.status != BroadcastStatus.CLAIMED:
            return broadcast, False
        broadcast.status = BroadcastStatus.CANCELLED
        broadcast.cancelled_at = datetime.now(timezone.utc)
        await self.db.flush()
        return broadcast, True
