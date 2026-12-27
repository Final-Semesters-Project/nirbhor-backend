from fastapi import Depends, APIRouter
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.dependencies import get_current_admin_or_super_admin
from app.core.i18n import get_lang
from app.db.session import get_db_session
from app.models.user_model import User
from app.schemas.category_schema import CategoryCreateSchema, CategoryResponse, CategoryResponseForAdmin, CategoryUpdateSchema
from app.services.category_service import CategoryService


router = APIRouter(prefix="/category", tags=["Category Management"])


@router.post(
    "/create",
    response_model=dict,
    summary="Create a new category",
)
async def create_new_category(
    data: CategoryCreateSchema,
    current_user: User = Depends(get_current_admin_or_super_admin),
    db: AsyncSession = Depends(get_db_session),
    lang: str = Depends(get_lang),
):
    return await CategoryService.create_category(data=data, db=db, lang=lang)


@router.get("/list", response_model=list[CategoryResponse])
async def get_categories(
    db: AsyncSession = Depends(get_db_session),
    lang: str = Depends(get_lang),
):
    """All categories for the seeker home page dropdown."""
    return await CategoryService.get_all_categories(db=db, lang=lang)


@router.get("/admin/list", response_model=list[CategoryResponseForAdmin])
async def get_categories_for_admin(
    current_user: User = Depends(get_current_admin_or_super_admin),
    db: AsyncSession = Depends(get_db_session),
    # lang: str = Depends(get_lang),
):
    """All categories with both names for the admin dashboard."""
    return await CategoryService.get_all_categories_for_admin(db=db)


@router.patch("/{category_id}")
async def update_category(
    category_id: int,
    data: CategoryUpdateSchema,
    current_user: User = Depends(get_current_admin_or_super_admin),
    db: AsyncSession = Depends(get_db_session),
    lang: str = Depends(get_lang),
):
    return await CategoryService.update_category(
        category_id=category_id, data=data, db=db, lang=lang
    )
