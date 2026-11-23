from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.app.core.auth import (
    AuthContext,
    get_auth_context,
    get_current_finance_owner,
)
from backend.app.database.session import get_db
from backend.app.models.finance_owner import FinanceOwner
from backend.app.schemas.finance_settings import (
    FinanceSettingsResponse,
    FinanceSettingsUpdate,
)
from backend.app.services.finance_settings_service import (
    get_finance_settings,
    update_finance_settings,
)

router = APIRouter(
    prefix="/settings",
    tags=["Finance Settings"],
)


@router.get(
    "/",
    response_model=FinanceSettingsResponse,
    summary="Get Finance Settings",
)
def get_settings(
    db: Session = Depends(get_db),
    ctx: AuthContext = Depends(get_auth_context),
):
    """
    Readable by owner and agents.

    Agents need kyc_field_rules / occupation_options so the borrower form
    matches Settings → Borrower form (required vs optional fields).
    Updates remain owner-only.
    """
    return get_finance_settings(
        db=db,
        finance_owner_id=ctx.finance_owner_id,
    )


@router.put(
    "/",
    response_model=FinanceSettingsResponse,
    summary="Update Finance Settings",
)
def update_settings(
    settings: FinanceSettingsUpdate,
    db: Session = Depends(get_db),
    current_owner: FinanceOwner = Depends(
        get_current_finance_owner,
    ),
):
    return update_finance_settings(
        db=db,
        finance_owner_id=current_owner.id,
        settings_data=settings,
    )