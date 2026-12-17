"""Configuration loader. Every value comes from the environment (Container Apps injects
Key Vault references as secretref env vars). Nothing secret has a default."""
import os
from functools import lru_cache


class Settings:
    def __init__(self) -> None:
        e = os.environ.get
        self.service_name = e("SERVICE_NAME", "unknown-service")
        self.log_level = e("LOG_LEVEL", "INFO")
        self.environment = e("ENVIRONMENT", "dev")
        self.database_url = e("DATABASE_URL", "")
        self.appinsights_cs = e("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
        # messaging: "eventgrid" in Azure, "pgbus" for local docker compose
        self.bus_backend = e("BUS_BACKEND", "pgbus")
        self.eventgrid_endpoint = e("EVENTGRID_ENDPOINT", "")
        self.bus_database_url = e("BUS_DATABASE_URL", "")
        self.subscription_name = e("SUBSCRIPTION_NAME", "")
        # auth
        self.jwt_issuer = e("JWT_ISSUER", "smarthospital-identity")
        self.jwt_audience = e("JWT_AUDIENCE", "smarthospital-api")
        self.jwt_public_key_url = e("JWT_PUBLIC_KEY_URL", "http://identity/.well-known/jwks.json")
        self.patient_ref_key = e("PATIENT_REF_HMAC_KEY", "")
        self.service_account_password = e("SERVICE_ACCOUNT_PASSWORD", "")
        self.identity_url = e("IDENTITY_URL", "http://identity")
        self.azure_client_id = e("AZURE_CLIENT_ID", "")

    def url(self, name: str, default: str = "") -> str:
        """Internal URL of another service, e.g. url('patient') -> PATIENT_URL."""
        return os.environ.get(f"{name.upper().replace('-', '_')}_URL", default or f"http://{name}")


@lru_cache
def settings() -> Settings:
    return Settings()
