from time import clock_getres

from asyncpg import ForeignKeyViolationError, UniqueViolationError
from fastapi import HTTPException, status
from loguru import logger
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.exceptions import DomainIntegrityError, DomainValidationError
from app.core.geo import to_lat_lng
from app.core.i18n import t
from app.core.cache import UserCacheService
from app.core.integrity_error_parser import parse_integrity_error
from app.core.security import Security
from app.models.user_model import Role, User
from app.repositories.provider_repository import ProviderRepository
from app.repositories.seeker_repository import SeekerRepository
from app.repositories.user_repository import UserRepository
from app.schemas.user_schema import AdminMeSchema, PreferredLanguageToggleSchema, ProviderMeSchema, SeekerMeSchema, UpdatePasswordSchema


class UserService:

    @staticmethod
    async def get_me(
        current_user: User, db: AsyncSession, lang: str
    ) -> SeekerMeSchema | ProviderMeSchema | AdminMeSchema:
        # Dynamically select the localized name variant
        localized_name = current_user.name_bn if lang == "bn" else current_user.name_en

        if current_user.role == Role.SEEKER:
            seeker_repo = SeekerRepository(db)

            profile = await seeker_repo.seeker_profile_data_for_get_me(current_user.id)

            if profile is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=t("user_not_found", lang),
                )

            point = to_lat_lng(profile.home_location)

            lat = point[0] if point else None
            lng = point[1] if point else None

            return SeekerMeSchema(
                user_id=current_user.id,
                role=current_user.role,
                phone=current_user.phone_en,
                name=localized_name,
                is_active=current_user.is_active,
                home_address=profile.home_address,
                latitude=lat,
                longitude=lng,
                created_at=current_user.created_at,
                preferred_lang=current_user.preferred_lang,
                photo_public_id=profile.photo_public_id,
                photo_url=profile.photo_url,
            )

        elif current_user.role == Role.PROVIDER:
            # fetch additional provider data from provider profile
            provider_repo = ProviderRepository(db)

            profile = await provider_repo.provider_profile_data_for_get_me(
                current_user.id
            )

            if profile is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=t("user_not_found", lang),
                )

            # Dynamically select the localized AI summary variant
            localized_summary = (
                profile.ai_review_summary_bn
                if lang == "bn"
                else profile.ai_review_summary_en
            )

            point = to_lat_lng(profile.base_location)

            lat = point[0] if point else None
            lng = point[1] if point else None

            base_address = profile.base_address if profile.base_address != "" else None

            return ProviderMeSchema(
                user_id=current_user.id,
                role=current_user.role,
                phone=current_user.phone_en,
                name=localized_name,
                is_active=current_user.is_active,
                verification_level=profile.verification_level,
                verification_status=profile.verification_status,
                latitude=lat,
                longitude=lng,
                base_address=base_address,
                working_radius_km=profile.working_radius_km,
                has_smartphone=profile.has_smartphone,
                is_available=profile.is_available,
                average_rating=profile.average_rating,
                photo_url=profile.photo_url,
                nid_url_front=profile.nid_url_front,
                nid_url_back=profile.nid_url_back,
                warning_status=profile.warning_status,
                ai_review_summary=localized_summary,
                created_at=current_user.created_at,
                verification_rejection_reason=profile.verification_rejection_reason,
                preferred_lang=current_user.preferred_lang,
            )

        # admin
        return AdminMeSchema(
            user_id=current_user.id,
            role=current_user.role,
            phone=current_user.phone_en,
            name=localized_name,
            is_active=current_user.is_active,
            created_at=current_user.created_at,
        )

    @staticmethod
    async def update_password(
            data: UpdatePasswordSchema,
            current_user: User, db: AsyncSession, lang: str
    ):
        # if len(data.new_password) < 8:
        #     raise HTTPException(
        #         status_code=status.HTTP_400_BAD_REQUEST,
        #         detail=t("password_too_short", lang),
        #     )

        user_repo = UserRepository(db)
        user = await user_repo.get_by_id(current_user.id)

        if user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=t("user_not_found", lang),
            )

        is_current_password_valid = await Security.verify_password_async(
            data.current_password,
            user.password_hash,
        )
        if not is_current_password_valid:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=t("invalid_current_password", lang),
            )

        new_password_hash = await Security.hash_password_async(data.new_password)
        await user_repo.update(instance=user, password_hash=new_password_hash)
        await db.commit()

        UserCacheService.set(str(user.id), user)

        return t("password_updated", lang)

    @staticmethod
    async def toggle_preferred_language(
        data: PreferredLanguageToggleSchema,
        current_user: User, db: AsyncSession, lang: str
    ):
        supported_user_roles = [Role.PROVIDER, Role.SEEKER]

        if current_user.role not in supported_user_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=t("can_not_update_lang", lang),
            )

        try:
            user_repo = UserRepository(db)

            user = await db.get(User, current_user.id)
            if user is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=t("user_not_found", lang),
                )

            updated_user = await user_repo.update(
                instance=user, preferred_lang=data.preferred_language
            )
            await db.commit()

            UserCacheService.set(str(updated_user.id), updated_user)

            return t("language_updated", lang)
        except IntegrityError as e:
            await db.rollback()
            raw = str(e.orig) if e.orig else str(e)
            readable = parse_integrity_error(raw, lang)

            # e.orig may be a string (SQLAlchemy asyncpg dialect behaviour) or
            # the actual asyncpg exception — handle both cases
            is_fk = (
                isinstance(e.orig, ForeignKeyViolationError)
                or "ForeignKeyViolationError" in raw
            )
            is_unique = (
                isinstance(e.orig, UniqueViolationError)
                or "UniqueViolationError" in raw
            )

            # unwrap the original asyncpg exception to route correctly
            if is_fk:
                logger.warning(
                    f"FK violation in user language update: {raw}")
                raise DomainValidationError(
                    error_message=readable,
                    raw_error=raw
                )
            if is_unique:
                logger.warning(
                    f"Unique violation in user language update: {raw}")
                raise DomainIntegrityError(
                    error_message=readable,
                    raw_error=raw
                )

            logger.error(
                f"IntegrityError in user language update: {raw}")
            raise DomainIntegrityError(
                error_message=readable, raw_error=raw)
        except (DomainIntegrityError, DomainValidationError):
            # let domain exceptions bubble up untouched to the global handler
            raise
        except Exception as e:
            await db.rollback()
            logger.error(f"Unexpected error in user language update: {e}")
            raise
