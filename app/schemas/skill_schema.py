from pydantic import BaseModel, ConfigDict, Field, model_validator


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
    name_en: str | None = Field(None, min_length=1, max_length=100)
    name_bn: str | None = Field(None, min_length=1, max_length=100)
    category_id: int | None = Field(None, gt=0)

    model_config = ConfigDict(str_strip_whitespace=True)

    @model_validator(mode="after")
    def _reject_explicit_nulls(self):
        nulls = sorted(
            f for f in self.model_fields_set if getattr(self, f) is None)
        if nulls:
            raise ValueError(f"{', '.join(nulls)} cannot be null.")
        return self
