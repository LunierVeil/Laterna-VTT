"""Read the single persisted active campaign. Selectors never grant authority."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.expression import ScalarSelect

from .models import Campaign, InstanceState, User


async def get_campaign(db: AsyncSession) -> Campaign:
    query = select(Campaign).join(InstanceState, InstanceState.active_campaign_id == Campaign.id).where(InstanceState.id == 1)
    return (await db.execute(query)).scalar_one()


async def find_user(db: AsyncSession, campaign: Campaign, name: str) -> User | None:
    return (
        await db.execute(select(User).where(User.campaign_id == campaign.id, User.name == name))
    ).scalar_one_or_none()


def experimental_primary_campaign_id() -> ScalarSelect[str]:
    """Compatible import; both visibility modes use the persisted pointer."""
    return (
        select(InstanceState.active_campaign_id)
        .where(InstanceState.id == 1)
        .correlate(None)
        .scalar_subquery()
    )
