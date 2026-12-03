"""Admin schemas for API requests and responses."""

from datetime import datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool


class SystemConfigResponse(BaseModel):
    """Response schema for system configuration."""

    key: str
    value: str
    description: Optional[str]
    updated_by: str
    updated_at: datetime

    class Config:
        """Pydantic config."""

        from_attributes = True


class SystemConfigUpdateRequest(BaseModel):
    """Request schema for updating system configuration."""

    value: str
    description: Optional[str] = None


class ConfigProbeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=64)
    base_url: str = Field(max_length=2048)


class DialogueProbeDraft(ConfigProbeDraft):
    model: str = Field(min_length=1, max_length=256)
    api_key: SecretStr = Field(max_length=4096)
    api_key_pool: SecretStr = Field(max_length=16384)


class EmbeddingProbeDraft(ConfigProbeDraft):
    model: str = Field(min_length=1, max_length=256)
    api_key: SecretStr = Field(max_length=4096)
    embedding_type: str = Field(max_length=32)
    group_id: str = Field(max_length=256)
    dimensions: int | None = Field(ge=1, le=65536, strict=True)


class WebSearchProbeDraft(ConfigProbeDraft):
    api_key: SecretStr = Field(max_length=4096)
    enabled: StrictBool
    learner_enabled: StrictBool
    max_results: int = Field(ge=1, le=5, strict=True)


class DocumentParseProbeDraft(ConfigProbeDraft):
    api_token: SecretStr = Field(max_length=4096)
    model_version: str = Field(max_length=64)
    enable_table: StrictBool
    enable_formula: StrictBool
    is_ocr: StrictBool
    language: str = Field(max_length=32)


class LLMModelTestRequest(BaseModel):
    """Candidate model-pool entry, tested before it is added."""

    id: str = Field(min_length=1, max_length=256)
    provider: str = Field(default="openai_compatible", max_length=64)
    base_url: str | None = Field(default=None, max_length=2048)
    api_key: SecretStr | None = Field(default=None, max_length=4096)


class SystemLogResponse(BaseModel):
    """Response schema for system log."""

    id: str
    log_type: str
    level: str
    module: str
    message: str
    details: Optional[dict]
    user_id: Optional[str]
    ip_address: Optional[str]
    timestamp: datetime

    class Config:
        """Pydantic config."""

        from_attributes = True


class SystemLogListResponse(BaseModel):
    """Response schema for system log list."""

    logs: List[SystemLogResponse]
    total: int


class UserBanRequest(BaseModel):
    """Request schema for banning/unbanning user."""

    reason: Optional[str] = Field(None, max_length=500)
    duration_days: Optional[int] = Field(None, ge=1)  # None for permanent ban


class UserResponse(BaseModel):
    """Response schema for user info."""

    id: str
    username: str
    email: str
    role: str
    class_id: Optional[str] = None
    course_name: Optional[str] = None
    teacher_tags: List[str] = Field(default_factory=list)
    config_permissions: Optional[Dict] = None
    is_active: bool
    is_banned: bool
    created_at: datetime
    last_active: Optional[datetime] = None


class UserListResponse(BaseModel):
    """Response schema for user list."""

    items: List[UserResponse]
    total: int


class UserCreateRequest(BaseModel):
    """Request schema for creating a user."""

    username: str = Field(..., min_length=1, max_length=50)
    email: str
    password: str = Field(..., min_length=6)
    role: str = Field(..., pattern="^(student|teacher|admin)$")
    class_id: Optional[str] = None
    teacher_tags: List[str] = Field(default_factory=list)
    config_permissions: Optional[Dict] = None


class UserUpdateRequest(BaseModel):
    """Request schema for updating a user."""

    username: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    class_id: Optional[str] = None
    teacher_tags: Optional[List[str]] = None
    config_permissions: Optional[Dict] = None
    is_active: Optional[bool] = None
    is_banned: Optional[bool] = None


class SystemStatsResponse(BaseModel):
    """Response schema for system statistics."""

    total_users: int
    active_projects: int
    system_load: float
    storage_used: int  # in bytes


class BroadcastRequest(BaseModel):
    """Request schema for broadcasting notification."""

    title: str = Field(..., min_length=1, max_length=100)
    body: str = Field(..., min_length=1, max_length=500)

class ActivityLogResponse(BaseModel):
    """Response schema for activity log."""

    id: str
    project_id: str
    user_id: str
    username: Optional[str] = None
    module: str
    action: str
    target_id: Optional[str] = None
    duration: int
    metadata: Optional[dict] = None
    timestamp: datetime

    class Config:
        """Pydantic config."""

        from_attributes = True


class ActivityLogListResponse(BaseModel):
    """Response schema for activity log list."""

    logs: List[ActivityLogResponse]
    total: int
