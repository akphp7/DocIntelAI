from pydantic import computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config= SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        
    )

    supabase_url: str
    supabase_annon_key: str 
    supabase_service_role_key: str 
    database_url: str

    openai_api_key:str 
    openAI_model:str
    