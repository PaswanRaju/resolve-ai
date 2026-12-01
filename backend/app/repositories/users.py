"""The users collection: usernames, roles and password hashes."""

import logging
from datetime import UTC, datetime
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from app.auth.passwords import hash_password, verify_password
from app.config import Settings
from app.models.user import Role, User

logger = logging.getLogger(__name__)

# The demo accounts: username, display name, role, and the setting that holds the password.
DEMO_USERS = [
    ("demo.requester", "Demo Requester", Role.REQUESTER, "demo_requester_password"),
    ("demo.engineer", "Demo Engineer", Role.ENGINEER, "demo_engineer_password"),
    ("demo.admin", "Demo Admin", Role.ADMIN, "demo_admin_password"),
]

PUBLIC = {"_id": 0, "password_hash": 0}


class UserRepository:
    def __init__(self, db: AsyncDatabase) -> None:
        self.users = db["users"]

    async def ensure_indexes(self) -> None:
        await self.users.create_index("username", unique=True)

    async def upsert(self, username: str, display_name: str, role: Role, password: str) -> None:
        doc: dict[str, Any] = {
            "display_name": display_name,
            "role": role.value,
            "password_hash": hash_password(password),
        }
        await self.users.update_one(
            {"username": username},
            {"$set": doc, "$setOnInsert": {"created_at": datetime.now(UTC)}},
            upsert=True,
        )

    async def get(self, username: str) -> User | None:
        doc = await self.users.find_one({"username": username}, PUBLIC)
        return User(**doc) if doc else None

    async def authenticate(self, username: str, password: str) -> User | None:
        doc = await self.users.find_one({"username": username})
        if not verify_password(password, doc["password_hash"] if doc else None):
            return None
        assert doc is not None
        return User(**{k: v for k, v in doc.items() if k not in ("_id", "password_hash")})

    async def ensure_demo_users(self, settings: Settings) -> list[str]:
        """Create or update the demo accounts that have a password set. Returns their names.

        Runs at every start, so changing a password in .env and restarting is enough.
        """
        created = []
        for username, display_name, role, setting in DEMO_USERS:
            password = getattr(settings, setting)
            if password:
                await self.upsert(username, display_name, role, password)
                created.append(username)
        if not created:
            logger.warning("No demo users: set DEMO_ENGINEER_PASSWORD (and others) in .env")
        return created
