from pydantic import BaseModel, ConfigDict


class SkillBaseSchema(BaseModel):
    name_en: str
    name_bn: str
    category_id: int


class SkillCreateSchema(SkillBaseSchema):
    pass


class SkillResponseSchema(BaseModel):
    id: int
    name: str   # localized
    category_id: int

    model_config = ConfigDict(from_attributes=True)


class SkillResponseSchemaForAdmin(BaseModel):
    id: int
    name_en: str
    name_bn: str
    category_id: int

    model_config = ConfigDict(from_attributes=True)


class SkillUpdateSchema(BaseModel):
    name_en: str | None = None
    name_bn: str | None = None
    category_id: int | None = None
