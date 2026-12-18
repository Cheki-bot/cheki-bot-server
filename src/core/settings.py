from typing import Annotated, Optional

from pydantic import BaseModel, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class LLMConfig(BaseModel):
    provider: str = "openai"
    model: str
    emb_model: str
    api_key: SecretStr
    temperature: float
    max_tokens: int
    context_length: int


class GoogleConfig(BaseModel):
    api_key: str
    data_filename: str
    folder_id: str


class MongoConfig(BaseModel):
    uri: str
    db_name: str
    collection_name: str = "vectors"
    index_name: str = "search_index"
    dimensions: int = 1536


class Settings(BaseSettings):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    # env vars
    llm: LLMConfig
    google: GoogleConfig
    mongo: MongoConfig
    allow_origins: Annotated[list[str], NoDecode]
    telegram_token: SecretStr
    # Secret sent by Telegram in the X-Telegram-Bot-Api-Secret-Token header. It must match the
    # secret_token passed to setWebhook; while unset, the webhook rejects every request.
    telegram_webhook_secret: Optional[SecretStr] = None
    chekibot_api: str
    # Number of reverse proxies in front of the app that append to X-Forwarded-For.
    # The client IP is read that many entries from the right, so clients cannot spoof it.
    trusted_proxy_hops: int = 1

    # model configurations
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="_",
        env_nested_max_split=1,
        # Ignore unknown variables (e.g. the old CHROMA_* ones) instead of failing at startup.
        extra="ignore",
    )

    @field_validator("allow_origins", mode="before")
    @classmethod
    def decode_allow_origins(cls, value: str) -> list[str]:
        return [origin.strip() for origin in value.split(",")]
